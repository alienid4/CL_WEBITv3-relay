// X26（W-U151-7）：某個 OS 分頁「沒有任何帳號列、但有稽核發現」（釋放重複序號：帳號列刪掉、發現保留），
// 兩支帳號儀表板的彙總數字卡與 OS 分頁不可被藏掉。掛載真元件、API 全假、無網路；示範資料只用 10.99.x。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import { useSort } from '../composables/useSort'

enableAutoUnmount(afterEach)

const Note = defineComponent({ setup(_p, { slots }) { return () => h('i', { class: 'note' }, slots.default?.()) } })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const th = defineComponent({ setup(_p, { slots }) { return () => h('th', slots.default?.()) } })
const tbl = defineComponent({ props: ['rows'], setup() { return () => h('div', { class: 'tbl' }) } })
const stubs = { InfoNote: Note, NuxtLink: pass, SortTh: th, V2Table: tbl }

type Bucket = 'linux' | 'windows' | 'aix' | 'unknown'
interface Fleet {
  accounts?: Bucket[]                 // 有帳號列的主機（一個字＝一台、一個帳號）
  findings?: Bucket[]                 // 稽核發現（一個字＝一筆高風險不合規）
  findingsDown?: boolean              // 稽核發現端點壞掉
  findingsFailTimes?: number          // 稽核發現端點前幾次壞掉，之後恢復
  hostsDown?: boolean                 // 盤點主機清單端點壞掉
}

let fleet: Fleet = {}
let calls: string[] = []
const api = async (url: string, o: any = {}) => {
  calls.push(url)
  const accounts = fleet.accounts ?? []
  if (url === '/api/accounts') {
    return { items: accounts.map((b, i) => ({ ip: `10.99.1.${i + 1}`, username: 'root', uid: 0, os_bucket: b })) }
  }
  if (url === '/api/accounts/inventoried-hosts') {
    if (fleet.hostsDown) throw new Error('boom-hosts')
    const counts: Record<string, number> = { linux: 0, windows: 0, aix: 0, ocp: 0, unknown: 0 }
    for (const b of accounts) counts[b] += 1
    return {
      items: accounts.map((b, i) => ({ ip: `10.99.1.${i + 1}`, os_bucket: b, accounts: 1, findings: 0, findings_high: 0, onboarded: true })),
      os_counts: counts,
      finding_buckets: [...new Set(fleet.findings ?? [])],
    }
  }
  if (url === '/api/accounts/findings') {
    if (fleet.findingsDown) throw new Error('boom-findings')
    if ((fleet.findingsFailTimes ?? 0) > 0) { fleet.findingsFailTimes! -= 1; throw new Error('boom-findings') }
    const os = o?.query?.os
    const items = (fleet.findings ?? []).map((b, i) => ({ ip: `10.99.2.${i + 1}`, os_bucket: b, severity: 'high', verdict: 'fail' }))
      .filter((f) => !os || f.os_bucket === os)
    return { items, summary: { has_data: true, fail_high: items.length, fail_medium: 0, unknown: 0, accounts: 0, privileged: 0, humans: 0 } }
  }
  if (url === '/api/accounts/ocp-clusters') return { enabled: true, clusters: [] }
  return { items: [] }
}

beforeEach(() => {
  fleet = {}
  calls = []
  for (const [k, v] of Object.entries({ ref, computed, onMounted, useLatest, useSort })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => ({ path: '/v2/inventory/matrix', query: {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true) }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('navigateTo', () => {})
  vi.stubGlobal('useApi', () => ({ apiFetch: api }))
  localStorage.clear()
})
afterEach(() => vi.unstubAllGlobals())

const DASHBOARDS = [
  ['新版', () => import('../components/v2/AccountDashboard.vue'), '還沒有帳號資料'],
  ['舊版', () => import('../components/AccountDashboard.vue'), '沒有帳號資料，到'],
] as const

describe.each(DASHBOARDS)('%s帳號儀表板：沒有帳號列但有稽核發現', (_name, load, emptyText) => {
  async function dash(f: Fleet, remembered?: Bucket | 'all') {
    fleet = f
    if (remembered) localStorage.setItem('acctDash.osTab', remembered)
    const { default: Dash } = await load()
    const w = mount(Dash, { global: { stubs, components: stubs } })
    await flushPromises(); await flushPromises()
    return w
  }
  /** 彙總數字卡上的值；卡片沒畫出來＝null */
  const card = (w: any, label: string): string | null => {
    const t = w.findAll('.tile').find((x: any) => {
      const l = x.find('.tl, .t-lbl')
      return l.exists() && l.text().startsWith(label)
    })
    return t ? t.find('.tn, .t-num').text().trim() : null
  }
  const tab = (w: any, key: string) => w.find(`[data-test="os-tab-${key}"]`)

  it('整個機隊沒有帳號列、只剩發現：不是空白畫面，數字卡看得到', async () => {
    const w = await dash({ findings: ['linux', 'linux'] })
    expect(w.text()).not.toContain(emptyText)
    expect(card(w, '稽核發現')).toBe('2')
    expect(card(w, '高風險不合規')).toBe('2')
  })

  it('Linux 分頁只剩沒有帳號列的主機（別的 OS 有帳號）：數字卡照畫', async () => {
    const w = await dash({ accounts: ['windows'], findings: ['linux'] }, 'linux')
    expect(tab(w, 'linux').attributes('aria-selected')).toBe('true')
    expect(card(w, '高風險不合規')).toBe('1')
    expect(card(w, '受稽核帳號')).toBe('0')
    // 中招卡是拿帳號列算的：沒有帳號列時不擺一排 0，照舊寫沒有帳號資料
    expect(w.find('[data-test="check-cards"]').exists()).toBe(false)
    expect(w.text()).toContain('Linux 主機沒有帳號資料')
  })

  it.each([['aix'], ['unknown']] as const)('%s 桶只剩沒有帳號列的主機：分頁仍在，點了看得到卡片', async (b) => {
    const w = await dash({ accounts: ['linux'], findings: [b] })
    expect(tab(w, b).exists()).toBe(true)
    await tab(w, b).trigger('click')
    await flushPromises(); await flushPromises()
    expect(card(w, '稽核發現')).toBe('1')
    expect(card(w, '高風險不合規')).toBe('1')
  })

  it('記住的分頁只剩發現：重開仍停在那一頁', async () => {
    const w = await dash({ accounts: ['linux'], findings: ['aix'] }, 'aix')
    expect(tab(w, 'aix').attributes('aria-selected')).toBe('true')
    expect(card(w, '高風險不合規')).toBe('1')
  })

  it('有帳號列的分頁照舊：中招卡還在', async () => {
    const w = await dash({ accounts: ['linux'], findings: ['linux'] })
    expect(w.find('[data-test="check-cards"]').exists()).toBe(true)
    expect(card(w, '受稽核帳號')).toBe('1')
    expect(w.text()).not.toContain('主機沒有帳號資料')
  })

  it('分頁沒有帳號也沒有發現：原本的空白提示照舊，不畫卡片', async () => {
    const w = await dash({ accounts: ['linux'], findings: ['linux'] }, 'windows')
    expect(w.text()).toContain('Windows 主機沒有帳號資料')
    expect(card(w, '高風險不合規')).toBe(null)
    expect(tab(w, 'aix').exists()).toBe(false)
    expect(tab(w, 'unknown').exists()).toBe(false)
  })

  it('完全沒有帳號也沒有發現：原本的空白畫面照舊', async () => {
    const w = await dash({})
    expect(w.text()).toContain(emptyText)
    expect(tab(w, 'linux').exists()).toBe(false)
  })

  it('稽核發現讀不到：顯示錯誤，不可當成沒有資料', async () => {
    const w = await dash({ findings: ['linux'], findingsDown: true })
    expect(w.text()).toContain('boom-findings')
    expect(w.text()).not.toContain(emptyText)
    expect(reds(w).length).toBe(1)
  })

  /** 畫面上的紅字（三種樣式） */
  const reds = (w: any) => w.findAll('.err, .err-line, .err-cell')
  const findingCalls = () => calls.filter((u) => u === '/api/accounts/findings').length

  it.each([
    ['有帳號也有發現', { accounts: ['linux', 'windows'], findings: ['linux'] } as Fleet],
    ['只剩發現', { findings: ['aix'] } as Fleet],
    ['什麼都沒有', {} as Fleet],
  ])('開頁對稽核發現只打一次（%s）', async (_t, f) => {
    await dash(f)
    expect(findingCalls()).toBe(1)
  })

  it('換一次分頁只多打一次稽核發現', async () => {
    const w = await dash({ accounts: ['linux', 'windows'], findings: ['linux'] })
    await tab(w, 'windows').trigger('click')
    await flushPromises(); await flushPromises()
    expect(findingCalls()).toBe(2)
  })

  it('稽核發現第一次讀失敗：一條紅字；換分頁讀到之後紅字消失、數字回來', async () => {
    const w = await dash({ accounts: ['linux', 'windows'], findings: ['windows'], findingsFailTimes: 1 }, 'linux')
    expect(reds(w).length).toBe(1)
    expect(w.text()).toContain('boom-findings')
    expect(card(w, '稽核發現')).toBe('—')
    await tab(w, 'windows').trigger('click')
    await flushPromises(); await flushPromises()
    expect(reds(w).length).toBe(0)
    expect(w.text()).not.toContain('boom-findings')
    expect(card(w, '稽核發現')).toBe('1')
    expect(card(w, '高風險不合規')).toBe('1')
  })

  it('主機清單讀不到：哪些分頁有發現是不知道，不畫成沒有帳號資料；紅字只有一條', async () => {
    const w = await dash({ findings: ['linux'], hostsDown: true })
    expect(w.text()).not.toContain(emptyText)
    expect(reds(w).length).toBe(1)
    expect(w.text()).toContain('boom-hosts')
    expect(card(w, '稽核發現')).toBe('1')
    await w.find('[data-test="hosts-toggle"]').trigger('click')     // 展開主機清單：不可以再多一條紅字、不可說沒收到
    await flushPromises()
    expect(reds(w).length).toBe(1)
    expect(w.text()).not.toContain('這一輪沒有收到任何主機的帳號資料')
  })

  it('主機清單讀不到、停在沒有帳號的分頁：不蓋成分頁空白，數字卡照畫', async () => {
    const w = await dash({ accounts: ['windows'], findings: ['linux'], hostsDown: true }, 'linux')
    expect(tab(w, 'linux').attributes('aria-selected')).toBe('true')
    expect(card(w, '高風險不合規')).toBe('1')
    expect(reds(w).length).toBe(1)
  })

  it('主機清單讀不到、帳號與發現也都是空的：仍然不畫空白畫面', async () => {
    const w = await dash({ hostsDown: true })
    expect(w.text()).not.toContain(emptyText)
    expect(w.text()).toContain('boom-hosts')
    expect(reds(w).length).toBe(1)
  })

  it('「全部」分頁沒有帳號列：不拼出「全部 主機」', async () => {
    const w = await dash({ findings: ['linux'] })
    expect(tab(w, 'all').attributes('aria-selected')).toBe('true')
    expect(w.text()).not.toContain('全部 主機')
    expect(w.text()).toContain('主機沒有帳號資料。')
  })

  it('OCP 分頁只剩發現：不把分頁的長名稱拼進主機句子', async () => {
    const w = await dash({ accounts: ['linux'], findings: ['ocp'] as any }, 'ocp' as any)
    expect(tab(w, 'ocp').attributes('aria-selected')).toBe('true')
    expect(w.text()).not.toContain('） 主機')
    expect(w.text()).toContain('OCP 主機')
  })
})
