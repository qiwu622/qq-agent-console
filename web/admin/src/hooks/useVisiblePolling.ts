import { useEffect, useRef } from 'react';

/** Read-only refresh: one request batch at a time, paused in background tabs. */
export function useVisiblePolling(refresh: () => Promise<unknown>, enabled = true, intervalMs = 5000) {
  const current = useRef(refresh);
  current.current = refresh;
  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let busy = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      clearTimeout(timer);
      if (!stopped && document.visibilityState === 'visible') timer = setTimeout(tick, intervalMs);
    };
    const tick = async () => {
      clearTimeout(timer);
      if (stopped || busy || document.visibilityState !== 'visible') return;
      busy = true;
      try { await current.current(); }
      catch { /* Callers retain their last data and display refresh failures. */ }
      finally { busy = false; schedule(); }
    };
    const onVisibility = () => {
      clearTimeout(timer);
      if (document.visibilityState === 'visible') void tick();
    };
    document.addEventListener('visibilitychange', onVisibility);
    schedule();
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [enabled, intervalMs]);
}
