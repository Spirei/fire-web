import type { TabConfig } from "./types";

type WorkspaceRoute = { key:string; url?:string };
export type WorkspaceVisit = "tab"|"link"|"history";

export const DATA_MANAGEMENT_TAB = { key: "data-management", label: "数据管理", url: "/data-management" } as const;
export const KLINE_ARCHIVE_TAB = { key: "kline-archive", label: "行情数据库", url: "/kline-archive" } as const;
export const TICKET_TAB = { key: "tickets", label: "工单中心", url: "/tickets" } as const;

export function withTicketTab(tabs: TabConfig[]): TabConfig[] {
  if (tabs.some(tab => tab.key === TICKET_TAB.key))
    return tabs.map(tab => tab.key === TICKET_TAB.key ? TICKET_TAB : tab);
  const afterUsers = tabs.findIndex(tab => tab.key === "users") + 1;
  const index = afterUsers || tabs.length;
  return [...tabs.slice(0, index), TICKET_TAB, ...tabs.slice(index)];
}

export const ACCOUNT_ASSETS_PATH = "/holdings";

export function legacyInvestmentLedgerDestination(query: URLSearchParams, tabs: readonly WorkspaceRoute[]) {
  if (query.get("section") !== "ledger") return null;
  const path = tabs.find(tab => tab.key === "holdings")?.url || ACCOUNT_ASSETS_PATH;
  const market = query.get("market");
  return market ? `${path}?${new URLSearchParams({ market })}` : path;
}

export function withDataManagementTab(tabs: TabConfig[]): TabConfig[] {
  if (tabs.some(tab => tab.key === DATA_MANAGEMENT_TAB.key)) return tabs;
  const afterLogs = tabs.findIndex(tab => tab.key === "activities") + 1;
  const index = afterLogs || tabs.length;
  return [...tabs.slice(0, index), DATA_MANAGEMENT_TAB, ...tabs.slice(index)];
}

export function withKlineArchiveTab(tabs: TabConfig[]): TabConfig[] {
  if (tabs.some(tab => tab.key === KLINE_ARCHIVE_TAB.key)) {
    return tabs.map(tab => tab.key === KLINE_ARCHIVE_TAB.key ? { ...tab, ...KLINE_ARCHIVE_TAB } : tab);
  }
  // Move the data tools together on the first visit. Honor later saved ordering.
  const management = tabs.find(tab => tab.key === DATA_MANAGEMENT_TAB.key);
  const remaining = tabs.filter(tab => tab.key !== DATA_MANAGEMENT_TAB.key);
  return [...remaining, KLINE_ARCHIVE_TAB, ...(management ? [management] : [])];
}

/** Match the longest owning route; a detail URL belongs to the same retained page. */
export function workspaceForPath(path:string,tabs:readonly WorkspaceRoute[]) {
  if(path==="/asset-pnl-analysis")return "pnl";
  return [...tabs].sort((a,b)=>(b.url||`/${b.key}`).length-(a.url||`/${a.key}`).length)
    .find(tab=>{const base=tab.url||`/${tab.key}`;return path===base||path.startsWith(base+"/");})?.key;
}

/** Explicit settings entries open their requested screen. History retains every page instance. */
export function workspaceDestination(key:string,tabs:readonly WorkspaceRoute[],memory:Map<string,string>,visit:WorkspaceVisit,url?:string,sub?:string|null) {
  const tab=tabs.find(tab=>tab.key===key);
  if(!tab&&key!=="pnl")return null;
  const base=key==="pnl"?"/asset-pnl-analysis":tab?.url||`/${key}`;
  const destination=visit!=="tab"&&url?url:key==="settings"?base+(sub?`?sub=${encodeURIComponent(sub)}`:""):memory.get(key)||base;
  return {url:destination,reset:key==="settings"&&visit!=="history",push:visit!=="history"};
}
