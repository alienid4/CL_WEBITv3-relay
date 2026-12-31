// U230：Push Agent 安裝包視窗要把主機端腳本實際要的東西交出來（腳本＋agent_key＋collector_url），
// 步驟裡的目錄、檔名、指令從 bootstrap_watcher.sh 與後端端點原始碼讀出來比，不各寫一份。假資料。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineAsyncComponent, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Suspense, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as ipf from '../utils/ipFilter'
import SortTh from '../components/SortTh.vue'
import { useSort, sortRows } from '../composables/useSort'
import { useClipboard } from '../composables/useClipboard'
import Table from '../components/v2/Table.vue'

enableAutoUnmount(afterEach)

const BACKEND = resolve(__dirname, '../../backend')
const SH = readFileSync(resolve(BACKEND, 'agent_scripts/bootstrap_watcher.sh'), 'utf-8')
const PY = readFileSync(resolve(BACKEND, 'routers/collect_scan.py'), 'utf-8')
const one = (re: RegExp, src: string) => { const m = src.match(re); if (!m) throw new Error(`讀不到 ${re}`); return m[1] }
const INCOMING = one(/^INCOMING_DIR="([^"]+)"/m, SH)
const BIN = one(/^BIN_DIR="([^"]+)"/m, SH)
const LOG_DIR = one(/^LOG_DIR="([^"]+)"/m, SH)
const DATA_FILES = [...SH.matchAll(/^check_data_file (\S+)$/gm)].map(m => m[1])
const WATCHER = `${BIN}/${one(/CRON_LINE="7 2 \* \* \* \$BIN_DIR\/(\S+)"/, SH)}`
const INSTALL_CMD = one(/"install_command": "([^"]+)"/, PY)
const SCRIPT_PATH = INSTALL_CMD.split(' ').pop()!

const KEY = 'TESTKEY_0123456789abcdef_fake'
const URL_ = 'http://10.99.0.1:8000'
const PKG = {
  ip: '10.99.1.20', asset_serial: 'AUTO-10.99.1.20', created_asset: true, collector_url: URL_, install_command: INSTALL_CMD,
  files: { agent_key: KEY, collector_url: URL_, 'bootstrap_watcher.sh': '#!/bin/sh\necho fake\n' },
}

let saved: { name: string; blob: Blob }[] = []
let copied: string[] = []
let release: (() => void) | null = null
const route = reactive({ query: {} as Record<string, any>, hash: '', path: '/v2/onboard' })

beforeEach(() => {
  route.query = { tab: 'pending' }; route.hash = ''; saved = []; copied = []; release = null
  localStorage.clear(); sessionStorage.clear()
  for (const [k, v] of Object.entries({ ...ipf, ref, reactive, computed, onMounted, onBeforeUnmount, watch, defineAsyncComponent, useSort, sortRows, useClipboard })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useRouter', () => ({ replace: () => {} }))
  vi.stubGlobal('useRuntimeConfig', () => ({ public: { apiBase: '' } }))
  vi.stubGlobal('useV2ExportName', () => () => '待納管')
  vi.stubGlobal('useTableExport', () => ({ exportTable: () => {}, busy: ref(false) }))
  vi.stubGlobal('useGuardedFetch', () => ({
    guardedFetch: async (url: string) => {
      if (url !== '/api/collect/agent-package') return {}
      if (release === null) return JSON.parse(JSON.stringify(PKG))
      return await new Promise((ok) => { release = () => ok(JSON.parse(JSON.stringify(PKG))) })
    },
  }))
  vi.stubGlobal('useApi', () => ({
    apiFetch: async (url: string) => {
      if (url === '/api/v2/onboard/pending') return { actionable_tabs: ['ssh'], pending_tabs: ['ssh'], tab_label: { ssh: 'SSH 收集' }, results: [] }
      if (url === '/api/onboard/failures') return { summary: { total: 0, by_reason: {} }, items: [] }
      if (url === '/api/v2/onboard/progress') return { server: { pct: 0, onboarded: 0, online: 0, gap_to_target: 0 }, target_pct: 90, observed: { observed_count: 0, days: 30, total: 0, by_family: [], cumulative_days: 0, month_end_crossed: true }, server_families: [], onboarded_total: 0, rows: [] }
      return {}
    },
  }))
  const blobs = new Map<string, Blob>()
  vi.spyOn(URL, 'createObjectURL').mockImplementation((b: any) => { const u = `blob:t${blobs.size}`; blobs.set(u, b); return u })
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    saved.push({ name: this.download, blob: blobs.get(this.getAttribute('href') || '')! })
  })
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (t: string) => { copied.push(t) } } })
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

const Pass = defineComponent({ setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const Page = defineComponent({ props: ['modelValue', 'tabs', 'width'], setup(_, { slots }) { return () => h('div', [slots.title?.(), slots.conclusion?.(), slots.tab?.()]) } })
const Link = defineComponent({ props: ['to'], setup(_, { slots }) { return () => h('a', slots.default?.()) } })

async function open() {
  const Onboard = (await import('../pages/v2/onboard.vue')).default
  const w = mount(defineComponent({ setup: () => () => h(Suspense, null, { default: () => h(Onboard) }) }),
    { global: { components: { V2Table: Table, SortTh, V2Page: Page, NuxtLink: Link }, stubs: { ClientOnly: Pass, InfoNote: true, V2BizLinks: true, V2OcpTag: true } } })
  await flushPromises(); await flushPromises()
  await w.findAll('button').find(b => b.text() === 'Push Agent 安裝包')!.trigger('click')
  return w
}
async function fetchPkg(w: any) {
  await w.find('input[aria-label="主機 IP"]').setValue(PKG.ip)
  await w.find('.pkgbox form').trigger('submit')
  await flushPromises()
}
const box = (w: any) => w.find('.pkgbox')
const closeBtn = (w: any) => box(w).findAll('button').find((b: any) => b.text() === '關閉')!

describe('6.1 Push Agent 安裝包', () => {
  it('腳本要的資料檔就是後端回應的那兩樣', () => {
    expect(DATA_FILES).toEqual(['agent_key', 'collector_url'])
    for (const f of [...DATA_FILES, 'bootstrap_watcher.sh']) expect(PY).toContain(`"${f}": `)
  })

  it('兩個資料檔都能下載成固定檔名、也能複製；金鑰不顯示在畫面、不進瀏覽器儲存與網址', async () => {
    const w = await open()
    await fetchPkg(w)
    for (const f of DATA_FILES) {
      await box(w).find(`[data-test="pkg-dl-${f}"]`).trigger('click')
      await box(w).find(`[data-test="pkg-cp-${f}"]`).trigger('click')
      await flushPromises()
    }
    expect(saved.map(s => s.name)).toEqual(DATA_FILES)
    expect(await Promise.all(saved.map(s => s.blob.text()))).toEqual([`${KEY}\n`, `${URL_}\n`])
    expect(copied).toEqual([KEY, URL_])
    expect(w.html()).not.toContain(KEY)
    expect(JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage })).not.toContain(KEY)
    expect(window.location.href).not.toContain(KEY)
    expect(document.querySelector('a[download]')).toBeNull()
  })

  it('步驟的目錄、檔名、指令跟腳本一致，.ready 最後才建', async () => {
    const w = await open()
    await fetchPkg(w)
    const cmds = box(w).find('[data-test="pkg-cmds"]').text().split('\n').map((s: string) => s.trim()).filter(Boolean)
    const dir = `${INCOMING}/webit3_${PKG.ip}`
    expect(cmds).toEqual([
      `chmod 600 ${DATA_FILES.map(f => `~/${f}`).join(' ')}`,
      `sudo mkdir ${dir}`,
      `sudo install -o root -g root -m 600 ${DATA_FILES.map(f => `~/${f}`).join(' ')} ${dir}/`,
      `rm -f ${DATA_FILES.map(f => `~/${f}`).join(' ')}`,
      `sudo touch ${dir}/.ready`,
      `sudo ${WATCHER}`,
    ])
    expect(SH).toContain('"$TASK_DIR/.ready"')
    expect(box(w).text()).toContain(SCRIPT_PATH)
    expect(box(w).text()).toContain(INSTALL_CMD)
    expect(box(w).text()).toContain(`${LOG_DIR}/run_auto_web3.log`)
    expect((box(w).find('textarea').element as HTMLTextAreaElement).value).toBe(PKG.files['bootstrap_watcher.sh'])
  })

  it('金鑰檔、回報位址檔、安裝腳本都不經過 /tmp；放進任務夾時擁有者 root、權限 600', async () => {
    const w = await open()
    await fetchPkg(w)
    const text = box(w).find('ol').text()
    for (const line of text.split('\n')) if (/agent_key|collector_url/.test(line)) expect(line).not.toContain('/tmp')
    expect(text).not.toContain('/tmp')
    expect(INSTALL_CMD).not.toContain('/tmp')
    expect(SCRIPT_PATH).toBe('~/bootstrap_watcher.sh')
    expect(text).toContain('install -o root -g root -m 600')
    expect(box(w).find('[data-test="pkg-cleanup"]').text()).toMatch(/刪掉.*下載.*agent_key.*collector_url/)
  })

  it('下載、複製的整個過程不把金鑰印到主控台', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug', 'trace', 'dir', 'table'] as const).map(m => vi.spyOn(console, m).mockImplementation(() => {}))
    const w = await open()
    await fetchPkg(w)
    for (const f of [...DATA_FILES, 'bootstrap_watcher.sh']) {
      const dl = box(w).find(`[data-test="pkg-dl-${f}"]`)
      if (dl.exists()) await dl.trigger('click')
      await box(w).find(`[data-test="${f === 'bootstrap_watcher.sh' ? 'pkg-cp-script' : `pkg-cp-${f}`}"]`).trigger('click')
      await flushPromises()
    }
    expect(JSON.stringify(spies.flatMap(s => s.mock.calls))).not.toContain(KEY)
  })

  it('換發金鑰的提醒在按下「取得安裝包」之前就看得到（不收在註裡）', async () => {
    const w = await open()
    expect(box(w).find('[data-test="pkg-rekey"]').text()).toContain('舊金鑰立即失效')
    const adopt = readFileSync(resolve(__dirname, '../pages/adopt.vue'), 'utf-8')
    expect(adopt).toMatch(/取得安裝包（換發金鑰）/)
  })

  it('關掉視窗就清掉，重開看不到上一台', async () => {
    const w = await open()
    await fetchPkg(w)
    await closeBtn(w).trigger('click')
    await w.findAll('button').find(b => b.text() === 'Push Agent 安裝包')!.trigger('click')
    expect(box(w).find('[data-test="pkg-dl-agent_key"]').exists()).toBe(false)
    expect(box(w).find('textarea').exists()).toBe(false)
  })

  it('還在取得中就關掉：晚到的回應不留下來', async () => {
    const w = await open()
    release = () => {}
    await fetchPkg(w)
    await closeBtn(w).trigger('click')
    release!()
    await flushPromises()
    await w.findAll('button').find(b => b.text() === 'Push Agent 安裝包')!.trigger('click')
    expect(box(w).find('[data-test="pkg-dl-agent_key"]').exists()).toBe(false)
  })

  it('舊納管頁用同一個元件，關掉就清掉', () => {
    const adopt = readFileSync(resolve(__dirname, '../pages/adopt.vue'), 'utf-8')
    expect(adopt).toContain('<AgentPackagePanel :pkg="pkg" />')
    expect(adopt).not.toContain("pkg.files['bootstrap_watcher.sh']")
  })
})
