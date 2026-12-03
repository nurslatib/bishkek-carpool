import { useEffect } from 'react'

/** Calls `refresh` now and then every `intervalMs` while the page is visible. */
export function usePolling(refresh: () => void, intervalMs: number) {
  useEffect(() => {
    refresh()
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') refresh() }, intervalMs)
    const onVisible = () => { if (document.visibilityState === 'visible') refresh() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [refresh, intervalMs])
}
