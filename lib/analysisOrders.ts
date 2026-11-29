import type { TradeOrder } from "./types";
import { accountReadHeaders } from "./privateReadContext";
import { platformRequest } from "./platformRequest";

type OrderRead = { orders: TradeOrder[]; reviewedHistory?: { unresolvedPositions: number } };

async function readOrders(path: string, ownerId: string, signal?: AbortSignal): Promise<OrderRead> {
  const result = await platformRequest<{code: number; data?: OrderRead}>(path, {
    signal, headers: accountReadHeaders(ownerId)
  }, 20000);
  if (result?.code !== 0 || !Array.isArray(result.data?.orders)) throw new Error("历史订单格式无效");
  return result.data;
}

const ORDERS = "/api/v1/orders?scope=all&limit=5000";
const APP_HISTORY = "&includeAppOrders=1&includeOrderHistory=1";
const MANAGED_HISTORY = "/api/v1/orders?scope=all" + APP_HISTORY + "&includeReviewedHistory=1";

/** The valuation consumers read their existing order authority. */
export async function readAnalysisOrders(ownerId: string, signal?: AbortSignal, includeAppOrders = false): Promise<TradeOrder[]> {
  return (await readOrders(ORDERS + (includeAppOrders ? APP_HISTORY : ""), ownerId, signal)).orders;
}

export function readManagedOrders(ownerId: string, signal: AbortSignal) {
  return readOrders(MANAGED_HISTORY, ownerId, signal);
}

export async function readManagedOrderFile(ownerId: string, signal: AbortSignal): Promise<Blob> {
  const response = await fetch(MANAGED_HISTORY + "&download=json", { signal, headers: accountReadHeaders(ownerId), cache: "no-store" });
  if (!response.ok || !response.headers.get("content-disposition")?.includes('filename="fire-orders.json"')) {
    throw new Error("订单 JSON 下载失败");
  }
  return response.blob();
}
