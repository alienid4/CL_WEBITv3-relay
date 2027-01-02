// 2026-12-06：dailycheck.vue 重複宣告 vmErr，vitest 全綠（那頁沒被掛載），到 221 `nuxi build` 才炸、部署中止。
// 這支把每一個 .vue 的 <script setup> 用 Vue 官方編譯器編一次：重複宣告、語法錯誤在 commit 階段就紅，不用等部署。
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const ROOT = join(__dirname, '..')
function walk(dir: string, out: string[] = []): string[] {
  for (const n of readdirSync(dir)) {
    if (n === 'node_modules' || n.startsWith('.')) continue
    const p = join(dir, n)
    if (statSync(p).isDirectory()) walk(p, out)
    else if (n.endsWith('.vue')) out.push(p)
  }
  return out
}
const FILES = [...walk(join(ROOT, 'pages')), ...walk(join(ROOT, 'components')), ...walk(join(ROOT, 'layouts'))]

describe('每個 .vue 都編得過（同 nuxi build 的 SFC 編譯）', () => {
  it('找得到檔案', () => { expect(FILES.length).toBeGreaterThan(100) })
  it('script setup 與 template 都沒有編譯錯誤', () => {
    const bad: string[] = []
    for (const f of FILES) {
      const rel = relative(ROOT, f)
      const { descriptor, errors } = parse(readFileSync(f, 'utf-8'), { filename: f })
      if (errors.length) { bad.push(`${rel}: ${String(errors[0])}`); continue }
      try {
        const s = (descriptor.script || descriptor.scriptSetup) ? compileScript(descriptor, { id: rel, inlineTemplate: false }) : null
        if (descriptor.template) {
          const t = compileTemplate({ source: descriptor.template.content, filename: f, id: rel, compilerOptions: { bindingMetadata: s?.bindings } })
          if (t.errors.length) bad.push(`${rel}: ${String(t.errors[0])}`)
        }
      } catch (e: any) { bad.push(`${rel}: ${String(e?.message || e).split('\n')[0]}`) }
    }
    expect(bad).toEqual([])
  }, 180_000)     // 編 300 多個檔，跟其他測試一起跑時會超過預設 5 秒
})
