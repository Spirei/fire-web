/** Briefly retain the current workspace while a destination's code is arriving. */
export function openWhenWorkspaceCodeIsReady(loading: Promise<void>, signal: AbortSignal, open: () => void) {
  if (signal.aborted) return;
  const timer = window.setTimeout(finish, 180);
  signal.addEventListener("abort", cancel, { once: true });

  let finished = false;
  function cancel() {
    finished = true;
    window.clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
  }
  function finish() {
    if (finished) return;
    cancel();
    if (!signal.aborted) open();
  }
  void loading.then(finish, finish);
}
