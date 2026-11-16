import { useEffect, useRef } from 'react';

/**
 * Re-run `load` when the user comes BACK to this tab — instead of polling on a timer.
 *
 * Background polling was the console's default (every 10-30s, per view, per open tab). On a
 * high-latency link (~300 ms per round trip, measured from a Mombasa ISP) each poll costs a
 * real request competing with whatever the user is actually clicking, in every tab they've
 * left open. Data is now fetched when it can be SEEN: on mount, after the user's own
 * actions, and when they return to the tab. `minGapMs` stops focus/visibility double-fires.
 */
export function useRefreshOnFocus(load: () => void, enabled = true, minGapMs = 10_000): void {
  const ref = useRef(load);
  ref.current = load;
  useEffect(() => {
    if (!enabled) return;
    let last = Date.now();
    const onBack = () => {
      if (document.visibilityState !== 'visible') return;
      if (Date.now() - last < minGapMs) return;
      last = Date.now();
      ref.current();
    };
    document.addEventListener('visibilitychange', onBack);
    window.addEventListener('focus', onBack);
    return () => {
      document.removeEventListener('visibilitychange', onBack);
      window.removeEventListener('focus', onBack);
    };
  }, [enabled, minGapMs]);
}

/**
 * A timer for the few places where live movement IS the feature (technician dots on the
 * fleet map, a campaign's delivery progress while it sends). It only ticks while the tab
 * is visible — a hidden tab makes no requests at all — and refreshes once on return.
 */
export function useVisibleInterval(fn: () => void, ms: number, enabled = true): void {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!enabled) return;
    let id: number | null = null;
    const start = () => {
      if (id === null) id = window.setInterval(() => ref.current(), ms);
    };
    const stop = () => {
      if (id !== null) { window.clearInterval(id); id = null; }
    };
    const onVis = () => {
      if (document.visibilityState === 'visible') { ref.current(); start(); } else stop();
    };
    if (document.visibilityState === 'visible') start();
    document.addEventListener('visibilitychange', onVis);
    return () => { stop(); document.removeEventListener('visibilitychange', onVis); };
  }, [ms, enabled]);
}
