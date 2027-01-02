// 清單沒有系統等級的頁面（漏斗、2.1、單台納管）：用已納管那支唯讀查詢補成 l1Confirm 吃的列；讀不到＝「讀取失敗」（仍要確認）
export async function l1Rows(apiFetch: (url: string, opts?: any) => Promise<any>, ips: string[], names: Map<string, string | undefined | null> = new Map()): Promise<any[]> {
  let info: any = null
  try { info = await apiFetch('/api/v2/onboard/host-info', { method: 'POST', body: { ips } }) } catch { info = null /* 讀不到＝下面照「讀取失敗」要求確認 */ }
  return ips.map(ip => ({ ip, name: names.get(ip) || info?.[ip]?.hostname, system: info?.[ip]?.biz, biz_level: info ? info[ip]?.biz_level : '讀取失敗' }))
}

// 納管前的 L1 確認（N19：納管會在主機上建帳號，L1 是最重要的系統）。等級還沒讀到／讀取失敗＝不能當成「不是 L1」，一樣要確認。
// 2.128.3：從 AdoptManaged 搬出來給納管漏斗共用；回 true＝可以繼續。
export function l1Confirm(rows: any[], verb = '重新納管'): boolean {
  const l1 = rows.filter((r: any) => r.biz_level === 'L1')
  const unk = rows.filter((r: any) => r.biz_level === '…' || r.biz_level === '讀取失敗')
  if (!l1.length && !unk.length) return true
  const names = l1.slice(0, 10).map((r: any) => `${r.name || r.hostname || r.ip}（${r.ip}・${r.system}）`).join('\n')
  const head = [l1.length ? `含 L1 主機 ${l1.length} 台：\n${names}${l1.length > 10 ? `\n…另 ${l1.length - 10} 台` : ''}` : '',
    unk.length ? `另有 ${unk.length} 台等級讀不到，無法排除是 L1` : ''].filter(Boolean).join('\n\n')
  return window.confirm(`${head}\n\n確定要繼續${verb}？`)
}
