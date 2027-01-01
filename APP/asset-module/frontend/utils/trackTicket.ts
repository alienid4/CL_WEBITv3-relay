// WR-N5（2.087.0）一鍵開工單：1.4 追蹤處理每一列產生工單草稿（主旨＋內容），使用者複製後貼到公司工單系統。
// 系統不串工單系統（公司用哪一套、欄位怎麼對要使用者提供），所以只產文字、不送出、不寫資料庫。
// 純函式：輸入追蹤處理的一列（/api/v2/track rows），輸出主旨與內容；缺的欄位整行不出現，不寫「—」湊數。

export interface TicketDraft { subject: string; body: string }

const s = (v: unknown) => String(v ?? '').trim()

export function ticketDraft(r: any, opts: { origin?: string; no?: string; now?: string } = {}): TicketDraft {
  const target = s(r?.target) || '（未命名）'
  const detail = s(r?.detail)
  const lv = s(r?.level)
  const cat = s(r?.cat_label)
  const head = [lv && `[${lv}]`, cat && `[${cat}]`].filter(Boolean).join('')
  const subject = `${head ? head + ' ' : ''}${target}${detail ? '：' + (detail.length > 40 ? detail.slice(0, 40) + '…' : detail) : ''}`
  const link = s(r?.link)
  const url = link ? (link.startsWith('/') ? `${s(opts.origin)}${link}` : link) : ''
  const lf = r?.last_fix
  const lines: [string, string][] = [
    ['對象', target + (s(r?.ip) ? `（${s(r.ip)}）` : '')],
    ['業務系統', s(r?.systems)],
    ['類別／等級', [cat, lv].filter(Boolean).join('／')],
    ['狀況', detail],
    ['第一次出現', s(r?.first_seen).slice(0, 16) || s(r?.since)],
    ['處理期限', s(r?.deadline).slice(0, 16)],
    ['通知對象', s(r?.notify)],
    ['建議處理', s(r?.advice)],
    ['上次怎麼解決', lf && s(lf.note) ? `${s(lf.at)} ${s(lf.by)}：${s(lf.note)}`.trim() : ''],
    ['證據', url],
  ]
  const src = ['IT 戰情室 1.4 追蹤處理', s(opts.no) && `第 ${s(opts.no)} 項`, s(r?.id) && `代號 ${s(r.id)}`, s(opts.now) && `產生於 ${s(opts.now)}`]
    .filter(Boolean).join('・')
  const body = lines.filter(([, v]) => v).map(([k, v]) => `${k}：${v}`).join('\n') + `\n\n來源：${src}`
  return { subject, body }
}

export const ticketText = (d: TicketDraft) => `主旨：${d.subject}\n\n${d.body}`
