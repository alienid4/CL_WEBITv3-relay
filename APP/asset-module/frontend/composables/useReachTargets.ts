// 6.2 設備收集四個頁籤共用（2.128.3）：會送去連線的位址只能是清單上看得到的。
// 勾選的＝目前清單上已勾的（表格另開 prune-hidden，把表格搜尋篩掉的勾選拿掉）；沒勾＝表格搜尋後剩下的整份清單。
import { computed, ref, watch, type Ref } from 'vue'

export function useReachTargets(picked: Ref<Record<string, boolean>>, rows: Ref<any[]>) {
  const tbl = ref<any>(null)
  const shown = ref<string[] | null>(null)
  // 用內容比對：表格每次重畫 filteredRows 都是新陣列，直接在畫面上讀它會一直互相觸發重畫
  watch(() => (tbl.value?.filteredRows ? (tbl.value.filteredRows as any[]).map(r => r.ip).join('\n') : null),
    (s) => { shown.value = s === null ? null : s.split('\n').filter(Boolean) })
  const pickedIps = computed<string[]>(() => rows.value.filter((r: any) => picked.value[r.ip]).map((r: any) => r.ip))
  const reachTargets = computed<string[]>(() => (pickedIps.value.length ? pickedIps.value : shown.value ?? rows.value.map((r: any) => r.ip)))
  return { tbl, pickedIps, reachTargets }
}
