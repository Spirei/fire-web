"use client";

import type { ComponentType } from "react";

// 仅在导航意图明确时取页面代码；不提前挂载，也不调用页面的数据接口。
const loaders: Record<string, () => Promise<unknown>> = {
  holdings: () => import("@/components/views/HoldingsView"),
  watchlist: () => import("@/components/views/WatchlistView"),
  // Prime the nested trend chunk alongside the page on navigation intent, not after its first render.
  // Importing code does not mount charts or start their data requests.
  assets: () => Promise.all([
    import("@/components/views/AssetAnalysisView"),
    import("@/components/PnlTrendChart")
  ]),
  fire: () => import("@/components/views/FireView"),
  activities: () => import("@/components/ApiRequests"),
  "data-management": () => import("@/components/views/DataManagementView"),
  earnings: () => import("@/components/views/EarningsCalendarView"),
  celebs: () => import("@/components/views/CelebsView"),
  trading: () => import("@/components/views/FeedView"),
  "kline-archive": () => import("@/components/views/KlineArchiveView"),
  settings: () => import("@/components/views/SettingsView"),
  tickets: () => import("@/components/FeedbackInbox"),
  users: () => import("@/components/views/UsersView"),
  library: () => import("@/components/views/AssetLibraryView"),
  cards: () => import("@/components/views/CardLibraryView"),
  "system-overview": () => import("@/components/views/SystemView"),
  "backup-recovery": () => import("@/components/views/BackupRecoveryView"),
  global: () => import("@/components/views/GlobalPreviewView"),
  pnl: () => import("@/components/AssetPnlAnalysis")
};
const loaded = new Map<string, Promise<void>>();
const ready = new Map<string, ComponentType<object>>();

// All three system routes use the same component with different mode props.
function moduleKey(key:string) {
  return key === "background-tasks" || key === "api-migration" ? "system-overview" : key;
}

/** Reuse evaluated page code on its first mount, without another lazy boundary. */
export function preloadedView(key:string) {return ready.get(moduleKey(key));}

export function preloadView(key: string, options: { required?: boolean } = {}) {
  if (typeof navigator === "undefined") return;
  key = moduleKey(key);
  const connection = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  if (!options.required && (connection?.saveData || ["slow-2g", "2g"].includes(connection?.effectiveType ?? ""))) return;
  if (!Object.prototype.hasOwnProperty.call(loaders, key)) return;
  const existing = loaded.get(key);
  if (existing) return existing;
  const pending = loaders[key]().then(value => {
    const page=(Array.isArray(value)?value[0]:value) as {default?:ComponentType<object>}|undefined;
    if(page?.default)ready.set(key,page.default);
  }, () => { loaded.delete(key); });
  loaded.set(key, pending);
  return pending;
}
