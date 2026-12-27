import { onBeforeUnmount } from 'vue'

export function useAutoRefresh(callback: () => void | Promise<void>, intervalMs: number) {
  let timer: number | undefined
  let inFlight = false
  let queued = false

  const run = async () => {
    if (inFlight) {
      queued = true
      return
    }
    inFlight = true
    try {
      await callback()
    } catch {
    } finally {
      inFlight = false
      if (queued) {
        queued = false
        void run()
      }
    }
  }

  const start = () => {
    if (timer !== undefined) return
    timer = window.setInterval(() => { void run() }, intervalMs)
  }

  const stop = () => {
    if (timer !== undefined) window.clearInterval(timer)
    timer = undefined
  }

  onBeforeUnmount(stop)
  return { run, start, stop }
}
