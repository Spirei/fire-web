"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { accountReadHeaders } from "@/lib/privateReadContext";
import { platformRequest, PlatformRequestError } from "@/lib/platformRequest";
import { startVisiblePolling } from "@/lib/visiblePolling";

export type Queue = { pending: number; latest: number | null; incoming: number | null };
const Context = createContext<{ queue?: Queue; refresh: () => void; sync: (queue: Queue) => void; denied: boolean }>({
  refresh: () => {}, sync: () => {}, denied: false,
});
export const useTicketQueue = () => useContext(Context);

// One small, foreground-only observation shared by both navigation layouts and the inbox.
export function TicketQueueProvider({ account, viewing, children }: {
  account: string | null; viewing: boolean; children: ReactNode;
}) {
  const [state, setState] = useState<{ account: string; queue?: Queue }>();
  const poller = useRef<ReturnType<typeof startVisiblePolling> | null>(null);
  const viewingRef = useRef(viewing);
  viewingRef.current = viewing;
  const refresh = useCallback(() => { void poller.current?.refresh(); }, []);
  const sync = useCallback((queue: Queue) => {
    if (!account) return;
    setState(old => old?.account === account && old.queue?.pending === queue.pending
      && old.queue.latest === queue.latest && old.queue.incoming === queue.incoming ? old : { account, queue });
  }, [account]);
  useEffect(() => {
    if (!account) return;
    const poll = startVisiblePolling({
      interval: () => viewingRef.current ? 20000 : 60000,
      async read(signal) {
        try {
          const queue = await platformRequest<Queue>("/api/admin/feedback/queue", {
            signal, headers: accountReadHeaders(account),
          }, 10000);
          if (!signal.aborted) setState(old => old?.account === account && old.queue?.pending === queue.pending
            && old.queue.latest === queue.latest && old.queue.incoming === queue.incoming ? old : { account, queue });
        } catch (error) {
          if (!signal.aborted && error instanceof PlatformRequestError && [401, 403].includes(error.status ?? 0)) {
            poll.stop();
            setState({ account });
          }
        }
      },
    });
    poller.current = poll;
    return () => { poll.stop(); poller.current = null; };
  }, [account]);
  const value = useMemo(() => ({
    queue: state && state.account === account ? state.queue : undefined,
    denied: state?.account === account && !state?.queue, refresh, sync,
  }), [account, state, refresh, sync]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function TicketBadge() {
  const { queue } = useTicketQueue();
  if (!queue?.pending) return null;
  return <b className="ticket-count" title={`${queue.pending} 个待处理工单`} aria-live="polite">
    {queue.pending > 99 ? "99+" : queue.pending}<span className="sr-only"> 个待处理工单</span>
  </b>;
}
