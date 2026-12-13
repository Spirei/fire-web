/** Retain the current workspace until the destination's code has loaded. */
export function openWhenWorkspaceCodeIsReady(loading: Promise<void>, signal: AbortSignal, open: () => void, failed: () => void) {
  if (signal.aborted) return;
  let settled = false;
  const timer = window.setTimeout(() => finish(failed), 12000);
  signal.addEventListener("abort", cancel, { once: true });

  function cancel() {
    settled = true;
    window.clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
  }
  function finish(callback: () => void) {
    if (settled) return;
    cancel();
    if (!signal.aborted) callback();
  }
  void loading.then(() => finish(open), () => finish(failed));
}
