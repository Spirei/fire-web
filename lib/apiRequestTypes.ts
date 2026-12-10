export type RequestSource = "web" | "ios" | "app" | "other";
export interface RequestFilters {
  entry: "all" | "app" | "v2" | "historical";
  period: "today" | "7d" | "30d";
  status: "all" | "success" | "4xx" | "5xx" | "cancelled";
  source: "all" | RequestSource;
  method: string;
  q: string;
  sort: "time" | "status" | "duration";
  dir: "asc" | "desc";
  page: number;
  anchor: number;
  day: string;
  year: number;
}
export interface ApiRequestLog {
  id: number; at: number; path: string; method: string;
  source: RequestSource; status: number; duration: number;
  timing?: string | null;
}
export interface RequestMetrics {
  total: number; errors: number; serverErrors: number; averageMs: number;
  sources: Record<RequestSource, number>;
}
export interface RequestSnapshot {
  revision: number;
  today: string;
  summary: RequestMetrics;
  chart: Array<{ key: string; count: number; errors: number }>;
  chartUnit: "hour" | "day";
  endpoints: Array<{ path: string; method: string; count: number; errors: number; averageMs: number }>;
  logs: ApiRequestLog[];
  pagination: { page: number; pageSize: number; total: number; anchor: number };
  heatmap: Record<string, number>;
  detailFrom: number;
}

export function requestDay(at = Date.now()) {
  return new Date(at + 8 * 3600_000).toISOString().slice(0, 10);
}

export function parseRequestFilters(params: URLSearchParams, now = Date.now()): RequestFilters {
  const pick = <T extends string>(key: string, allowed: readonly T[], fallback: T): T => {
    const value = params.get(key); return allowed.includes(value as T) ? value as T : fallback;
  };
  const int = (key: string, fallback: number, max: number) => {
    const value = Number(params.get(key)); return Number.isSafeInteger(value) && value > 0 ? Math.min(value, max) : fallback;
  };
  const today = requestDay(now);
  const year = Number(today.slice(0, 4));
  const selectedYear = int("rYear", year, year);
  const day = params.get("rDay") || "";
  const validDay = /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(Date.parse(`${day}T00:00:00Z`)) && new Date(`${day}T00:00:00Z`).toISOString().slice(0, 10) === day && day <= today;
  const search = (params.get("rQ") || "").trim().slice(0, 120);
  const oldEntry = !params.has("rEntry") && (search === "/api/app/" || search === "/api/v2/") ? search.slice(5, -1) : "";
  return {
    entry: pick("rEntry", ["all", "app", "v2", "historical"], oldEntry === "app" || oldEntry === "v2" ? oldEntry : "all"),
    period: pick("rPeriod", ["today", "7d", "30d"], "today"),
    status: pick("rStatus", ["all", "success", "4xx", "5xx", "cancelled"], "all"),
    source: pick("rSource", ["all", "web", "ios", "app", "other"], "all"),
    method: pick("rMethod", ["all", "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "OTHER"], "all"),
    q: oldEntry ? "" : search,
    sort: pick("rSort", ["time", "status", "duration"], "time"),
    dir: pick("rDir", ["asc", "desc"], "desc"),
    page: int("rPage", 1, 5000), anchor: int("rAnchor", 0, Number.MAX_SAFE_INTEGER),
    day: validDay && day >= `${year - 1}-01-01` ? day : "",
    year: selectedYear >= year - 1 ? selectedYear : year
  };
}

export type InitialRequestLogs = { key: string; at: number; snapshot: RequestSnapshot };

export const FILTER_KEYS: Record<keyof RequestFilters, string> = { entry: "rEntry", period: "rPeriod", status: "rStatus", source: "rSource", method: "rMethod", q: "rQ", sort: "rSort", dir: "rDir", page: "rPage", anchor: "rAnchor", day: "rDay", year: "rYear" };

export function filterParams(filters: RequestFilters) {
  const params = new URLSearchParams();
  for (const key of Object.keys(FILTER_KEYS) as Array<keyof RequestFilters>) {
    const value = filters[key];
    if (key === "sort" && value === "time" || key === "dir" && value === "desc") continue;
    if (value !== "" && value !== "all" && value !== 0) params.set(FILTER_KEYS[key], String(value));
  }
  return params;
}
