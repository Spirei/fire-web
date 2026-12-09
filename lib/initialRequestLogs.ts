import { filterParams, parseRequestFilters, type InitialRequestLogs, type RequestSnapshot } from "./apiRequestTypes";

export async function initialRequestLogs(
  query: URLSearchParams,
  read: <T>(path: string) => Promise<T>,
): Promise<InitialRequestLogs | undefined> {
  const params = filterParams(parseRequestFilters(query));
  params.set("heatmap", "0");
  const key = params.toString();
  const result = await read<{ code: number; data?: RequestSnapshot }>(`/api/request-logs?${key}`);
  if (result.code === 0 && result.data) {
    return { key, snapshot: result.data, at: Date.now() };
  }
}
