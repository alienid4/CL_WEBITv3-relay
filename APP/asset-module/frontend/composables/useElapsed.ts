import { getCurrentInstance, onBeforeUnmount, ref } from 'vue'

/** 「收集中… 已等 N 秒」的計時（U121）：start() 歸零開始、stop() 停；元件卸載時自動停，不留計時器。 */
export function useElapsed() {
  const sec = ref(0)
  let timer: ReturnType<typeof setInterval> | null = null
  let t0 = 0
  function stop() {
    if (timer) clearInterval(timer)
    timer = null
  }
  function start() {
    stop()
    t0 = Date.now()
    sec.value = 0
    timer = setInterval(() => { sec.value = Math.floor((Date.now() - t0) / 1000) }, 1000)
  }
  if (getCurrentInstance()) onBeforeUnmount(stop)
  return { sec, start, stop }
}
