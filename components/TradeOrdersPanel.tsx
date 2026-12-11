"use client";

import Pagination from "@/components/Pagination";
import AppModal from "@/components/AppModal";
import { IconButton, Capsule } from "@/components/Capsule";

import { clientRequestId } from "@/lib/randomId";
import { accountReadHeaders } from "@/lib/privateReadContext";
import { PlatformRequestError, platformRequest } from "@/lib/platformRequest";
import { formatOrderTime,isOrderToday,orderDateKey } from "@/lib/orderTime";
import OrderHistory from "@/components/OrderHistory";
import { holdingAccountMarket } from "@/lib/stockAccount";
import StockConnectBadge from "@/components/StockConnectBadge";
import MobileExplanation from "@/components/MobileExplanation";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { IconFilter, IconFilterOff } from "@tabler/icons-react";
import { fmtMoney, fmtNum, fmtPrice, fmtQty, fmtTradePrice } from "@/lib/format";
import { marketMeta, type Quote, type TradeOrder } from "@/lib/types";
import MarketIcon from "@/components/MarketIcon";
import SafeAssetImage from "@/components/SafeAssetImage";
import { showToast } from "@/lib/toast";
import { usePersistedState } from "@/lib/usePersistedState";
import { FlatCheckbox } from "@/components/HoldingColumnManager";
import RefreshButton from "@/components/RefreshButton";
import DeleteIcon from "@/components/DeleteIcon";
import EtfDoubleBadge from "@/components/EtfDoubleBadge";
import { appConfirm } from "@/lib/appDialog";
import { ensureStockIcons } from "@/lib/useAssetIcons";
import styles from "./OrderReadView.module.css";

type OrderTab = "today" | "history" | "strategy";
type StatusFilter = "all" | "filled" | "pending" | "cancelled" | "expired";

const CURRENCY_BY_MARKET: Record<string, string> = {
  US: "USD",
  HK: "HKD",
  CN: "CNY",
  JP: "JPY",
  KR: "KRW",
  SG: "SGD",
  UK: "GBP"
};
const ORDER_TYPE_LABEL: Record<string, string> = {
  market: "市价单",
  limit: "限价单",
  trigger_buy: "到价买入",
  trigger_sell: "到价卖出",
  rebound_buy: "反弹买入",
  rebound_sell: "回落卖出"
};
const VALIDITY_LABEL: Record<string, string> = { day: "当日有效", gtc: "撤单前有效", custom: "自定义有效期" };
const STATUS_LABEL: Record<string, string> = { filled: "已成交", pending: "待成交", cancelled: "已撤销", expired: "已失效", imported_suspended: "已暂停", rejected: "已拒绝" };
function orderTypeLabel(order: TradeOrder): string {
  if (order.side === "dividend") return "股息入账";
  if (order.reviewedExecution) return "—";
  return ORDER_TYPE_LABEL[order.orderType] ?? "限价单";
}
function validityLabel(order: TradeOrder): string {
  if (order.side === "dividend" || order.reviewedExecution) return "—";
  if (order.executionModel === "app_order_mirror") return order.tif || "—";
  return VALIDITY_LABEL[order.tif] ?? "当日有效";
}

function executionTimeLabel(order: TradeOrder): string {
  return order.reviewedExecution?.dateOnly
    ? order.tradedAt.slice(0, 10).replaceAll("-", "/")
    : formatOrderTime(order.tradedAt, order.market);
}

function orderSideLabel(order: TradeOrder): string {
  if (order.reviewedExecution?.cashDate) return "中签";
  return order.side === "buy" ? "买入" : order.side === "sell" ? "卖出" : "股息";
}

function orderStatusLabel(order: TradeOrder): string {
  return order.reviewedExecution ? "账单成交" : STATUS_LABEL[order.status] ?? "状态未知";
}

type OrderColumnKey =
  | "actions" | "status" | "market" | "code" | "name" | "side" | "orderType"
  | "qty" | "price" | "triggerPrice" | "currency" | "tradedAt" | "avgPrice"
  | "filledQty" | "amount" | "remainingQty" | "cancelledQty"
  | "validity" | "session" | "triggerStatus" | "orderNo" | "rejectReason";

interface OrderColumnDef {
  key: OrderColumnKey;
  label: string;
  align: "left" | "center" | "right";
  defaultVisible: boolean;
  sortable: boolean;
  minWidth: number;
}

interface OrderColumnPref {
  key: OrderColumnKey;
  visible: boolean;
}

interface OrderSort {
  key: OrderColumnKey;
  dir: "asc" | "desc";
}

interface ExportRecord {
  id: string;
  range: string;
  status: "成功";
  fileName: string;
  time: string;
  size: string;
  url: string;
}

interface ImportGroupResult {
  market: string;
  code: string;
  recordId: string;
  orderCount: number;
  action: "imported" | "skipped" | "option";
  reason?: string;
}

interface ImportResultData {
  previewId: string;
  rows: { rowIndex: number; state: "ready" | "blocked" | "ignored" | "duplicate"; market?: string; code?: string; quantity?: string; fees?: string; currency?: string; reason?: string }[];
  dryRun: boolean;
  fileName: string;
  totalFilled: number;
  imported: number;
  skipped: number;
  duplicated: number;
  groups: ImportGroupResult[];
}

const EXPORT_HISTORY_KEY = "fire:orders:export-history:v1";
const TIME_POPOVER_KEY = "fire:orders:time-popover:v1";
/** 订单列设置全局共享（资产分析 / 我的持仓详情两处一致，勾选即自动保存并全站生效） */
const ORDER_COLUMNS_KEY = "fire:orders:columns:v2";

interface TimePopoverConfig {
  width: number;
  height: number | null;
  dx: number;
  dy: number;
}

function loadTimePopover(): TimePopoverConfig | null {
  try {
    const raw = JSON.parse(localStorage.getItem(TIME_POPOVER_KEY) || "null");
    if (!raw || typeof raw !== "object") return null;
    const width = Number.isFinite(raw.width) ? Math.max(360, Math.min(raw.width, window.innerWidth - 16)) : 680;
    const height = raw.height == null ? null : Number.isFinite(raw.height) ? Math.max(260, Math.min(raw.height, window.innerHeight - 16)) : null;
    const dx = Number.isFinite(raw.dx) ? raw.dx : 0;
    const dy = Number.isFinite(raw.dy) ? raw.dy : 0;
    return { width, height, dx, dy };
  } catch {
    return null;
  }
}

type OrderTypeFilter = "all" | "stock" | "etf";
interface TimeFilterState {
  mode: "all" | "today" | "7d" | "30d" | "1y" | "custom";
  start: string;
  end: string;
}
const DEFAULT_TIME_FILTER: TimeFilterState = { mode: "all", start: "", end: "" };

function orderTypeOf(order: TradeOrder): "stock" | "etf" {
  return /ETF|做多|杠杆/i.test(order.name) ? "etf" : "stock";
}

function localIso(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function shiftDays(iso: string, days: number): string {
  const date = new Date(`${iso}T00:00:00`);
  date.setDate(date.getDate() + days);
  return localIso(date);
}

function timeRangeFor(mode: TimeFilterState["mode"]): { start: string; end: string } {
  const today = localIso(new Date());
  if (mode === "today") return { start: today, end: today };
  if (mode === "7d") return { start: shiftDays(today, -6), end: today };
  if (mode === "30d") return { start: shiftDays(today, -29), end: today };
  if (mode === "1y") return { start: shiftDays(today, -364), end: today };
  return { start: "", end: "" };
}

function timeDisplay(filter: TimeFilterState): string {
  if (filter.mode === "all") return "委托时间";
  if (filter.mode === "custom" && filter.start && filter.end) {
    return `委托时间:${filter.start.slice(5).replace("-", "/")}–${filter.end.slice(5).replace("-", "/")}`;
  }
  const label = filter.mode === "today" ? "当日" : filter.mode === "7d" ? "近7天" : filter.mode === "30d" ? "近30天" : "近1年";
  return `委托时间:${label}`;
}

const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];
function shiftMonth(value: Date, delta: number) {
  return new Date(value.getFullYear(), value.getMonth() + delta, 1);
}

function loadExportHistory(ownerId: string): ExportRecord[] {
  try {
    const raw = JSON.parse(localStorage.getItem(`${EXPORT_HISTORY_KEY}:${ownerId}`) || "[]");
    return Array.isArray(raw) ? raw.filter((item): item is ExportRecord => item && typeof item.url === "string" && item.url.startsWith("/api/trading/history/export?")) : [];
  } catch {
    return [];
  }
}

/** 复制文本：优先 Clipboard API（安全上下文），失败回退 execCommand，兼容局域网 IP 等非安全上下文 */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* 走回退方案 */
  }
  try {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.top = "0";
    textarea.style.left = "0";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.focus();
    textarea.select();
    const ok = document.execCommand("copy");
    textarea.remove();
    return ok;
  } catch {
    return false;
  }
}

const ORDER_COLUMNS: OrderColumnDef[] = [
  { key: "actions", label: "操作", align: "left", defaultVisible: true, sortable: false, minWidth: 168 },
  { key: "status", label: "订单状态", align: "left", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "market", label: "市场", align: "left", defaultVisible: true, sortable: true, minWidth: 80 },
  { key: "code", label: "股票代码", align: "left", defaultVisible: true, sortable: true, minWidth: 156 },
  { key: "name", label: "股票名称", align: "left", defaultVisible: true, sortable: true, minWidth: 220 },
  { key: "side", label: "方向", align: "center", defaultVisible: true, sortable: true, minWidth: 70 },
  { key: "orderType", label: "委托类型", align: "left", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "qty", label: "委托数量", align: "right", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "price", label: "委托价格", align: "right", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "triggerPrice", label: "触发价格", align: "right", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "currency", label: "币种", align: "left", defaultVisible: true, sortable: true, minWidth: 70 },
  { key: "tradedAt", label: "委托时间", align: "left", defaultVisible: true, sortable: true, minWidth: 210 },
  { key: "avgPrice", label: "成交均价", align: "right", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "filledQty", label: "成交数量", align: "right", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "amount", label: "成交金额", align: "right", defaultVisible: true, sortable: true, minWidth: 110 },
  { key: "remainingQty", label: "剩余挂单数量", align: "right", defaultVisible: true, sortable: true, minWidth: 110 },
  { key: "cancelledQty", label: "撤/废单数量", align: "right", defaultVisible: true, sortable: true, minWidth: 100 },
  { key: "validity", label: "有效期", align: "left", defaultVisible: true, sortable: true, minWidth: 100 },
  { key: "session", label: "时段", align: "left", defaultVisible: true, sortable: true, minWidth: 140 },
  { key: "triggerStatus", label: "触发状态", align: "left", defaultVisible: true, sortable: true, minWidth: 90 },
  { key: "orderNo", label: "订单号", align: "left", defaultVisible: true, sortable: true, minWidth: 150 },
  { key: "rejectReason", label: "驳回原因", align: "left", defaultVisible: true, sortable: true, minWidth: 90 },
];

const DEFAULT_ORDER_COLUMNS: OrderColumnPref[] = ORDER_COLUMNS.map((column) => ({
  key: column.key,
  visible: column.defaultVisible
}));

function normalizeOrderColumns(value: unknown): OrderColumnPref[] {
  if (!Array.isArray(value)) return DEFAULT_ORDER_COLUMNS.map((item) => ({ ...item }));
  const seen = new Set<OrderColumnKey>();
  const normalized: OrderColumnPref[] = [];
  value.forEach((item) => {
    if (!item || typeof item !== "object") return;
    const raw = item as { key?: unknown; visible?: unknown };
    if (typeof raw.key !== "string") return;
    const key = raw.key as OrderColumnKey;
    if (!ORDER_COLUMNS.some((column) => column.key === key) || seen.has(key)) return;
    seen.add(key);
    normalized.push({ key, visible: raw.visible !== false });
  });
  ORDER_COLUMNS.forEach((column) => {
    if (!seen.has(column.key)) normalized.push({ key: column.key, visible: column.defaultVisible });
  });
  // 操作列固定首位（详情/编辑/删除入口），不随本地保存的顺序改变
  const actionsIndex = normalized.findIndex((item) => item.key === "actions");
  if (actionsIndex > 0) {
    const [actions] = normalized.splice(actionsIndex, 1);
    normalized.unshift(actions);
  }
  return normalized;
}

function currencyCode(market: string) {
  return CURRENCY_BY_MARKET[(market || "").toUpperCase()] ?? (marketMeta(market).code.replace(/[$¥₩]$/, "") || "—");
}

interface FilterOption {
  value: string;
  label: string;
  icon?: React.ReactNode;
}

/** 券商风格筛选控件（参考图）：单行按钮，选中值/展开时蓝色边框高亮 */
function FilterSelect({
  display,
  value,
  icon,
  options,
  onSelect,
  highlight = false,
  compact = false,
}: {
  /** 按钮完整文字，如「市场:美股」「订单状态:已成交」 */
  display: string;
  value: string;
  icon?: React.ReactNode;
  options: FilterOption[];
  onSelect: (value: string) => void;
  /** 是否蓝色高亮（有选中值或菜单展开） */
  highlight?: boolean;
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("mousedown", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        aria-expanded={open}
        data-filtered={highlight}
        className={compact ? styles.orderStatusButton : `inline-flex h-8 items-center gap-1.5 rounded-[9px] border px-3 text-xs font-medium transition-colors ${
          open || highlight
            ? "border-[#3297f6] bg-[#3297f6]/5 text-[#3297f6] dark:bg-[#3297f6]/10 dark:text-[#8ec2ff]"
            : "border-edge bg-white text-ink hover:bg-brand-hover dark:border-white/10 dark:bg-[#1c222d] dark:text-white dark:hover:bg-white/10"
        }`}
      >
        {icon}
        <span>{display}</span>
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className={`h-3 w-3 opacity-70 transition-transform ${open ? "rotate-180" : ""}`}>
          <path d="m5 7 5 5 5-5" />
        </svg>
      </button>
      {open && (
        <div className="absolute left-0 top-full z-50 mt-1 min-w-[150px] overflow-hidden rounded-xl border border-edge-strong bg-white p-1 shadow-xl dark:border-white/10 dark:bg-[#1b2029]">
          {options.map((option) => (
            <button
              key={option.value}
              type="button"
              onClick={() => {
                onSelect(option.value);
                setOpen(false);
              }}
              className={`flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left text-xs transition-colors ${
                option.value === value
                  ? "bg-[#3297f6]/15 font-bold text-[#3297f6] dark:text-[#8ec2ff]"
                  : "text-ink hover:bg-bg-gray dark:text-white dark:hover:bg-white/5"
              }`}
            >
              <span className="flex items-center gap-2">{option.icon}{option.label}</span>
              {option.value === value && (
                <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className="h-3 w-3">
                  <path d="m2.4 6.4 2.5 2.5 4.7-5.8" />
                </svg>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default function TradeOrdersPanel({
  orders,
  ownerId,
  stockIcons = {},
  storageKey = "fire:orders:tab",
  onEdit,
  onDelete,
  deletingId = null,
  loading = false,
  bare = false,
  recordId,
  onRefresh,
  onDownloadJSON,
  downloadingJSON = false,
  quotes,
  readOnly = false,
}: {
  orders: TradeOrder[];
  ownerId: string;
  stockIcons?: Record<string, string>;
  storageKey?: string;
  onEdit?: (order: TradeOrder) => void;
  onDelete?: (order: TradeOrder) => void;
  deletingId?: string | null;
  /** 数据加载中（仅在没有已有数据时展示加载态，避免刷新闪加载） */
  loading?: boolean;
  /** 嵌入已有卡片时使用，去掉外层卡片样式 */
  bare?: boolean;
  /** 单只持仓场景：导出仅导出该持仓的订单 */
  recordId?: string;
  /** 刷新订单（实际重取数据） */
  onRefresh?: () => Promise<void> | void;
  onDownloadJSON?: () => Promise<void>;
  downloadingJSON?: boolean;
  quotes?: Record<string, Quote>;
  readOnly?: boolean;
}) {
  const [tab, setTab] = usePersistedState<OrderTab>(storageKey, "today");
  const [marketFilter, setMarketFilter] = usePersistedState<string>(`${storageKey}:market`, "ALL");
  const [typeFilter, setTypeFilter] = usePersistedState<OrderTypeFilter>(`${storageKey}:type`, "all");
  const [statusFilter, setStatusFilter] = usePersistedState<StatusFilter>(`${storageKey}:status`, "all");
  const [timeFilter, setTimeFilter] = usePersistedState<TimeFilterState>(`${storageKey}:time`, DEFAULT_TIME_FILTER);
  const [columnPrefs, setColumnPrefs] = usePersistedState<OrderColumnPref[]>(ORDER_COLUMNS_KEY, DEFAULT_ORDER_COLUMNS.map((item) => ({ ...item })));
  const [sort, setSort] = usePersistedState<OrderSort | null>(`${storageKey}:sort`, { key: "tradedAt", dir: "desc" });
  const [showQueryFilters, setShowQueryFilters] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [columnManagerOpen, setColumnManagerOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [timeOpen, setTimeOpen] = useState(false);
  const [timePos, setTimePos] = useState<{ left: number; bottom?: number; top?: number; up: boolean; caretLeft: number } | null>(null);
  const [timeDrag, setTimeDrag] = useState<{ dx: number; dy: number }>({ dx: 0, dy: 0 });
  const [timeDragged, setTimeDragged] = useState(false);
  const [timeSize, setTimeSize] = useState<{ width: number; height: number | null }>({ width: 680, height: null });
  const [timeDraft, setTimeDraft] = useState<{ start: string; end: string }>({ start: "", end: "" });
  const [timeMonth, setTimeMonth] = useState(() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), 1);
  });
  const [exportDetail, setExportDetail] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [recentExports, setRecentExports] = useState<ExportRecord[]>(() => typeof window === "undefined" ? [] : loadExportHistory(ownerId));
  // 搜索（带联想）与分页
  const [searchQuery, setSearchQuery] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const searchRef = useRef<HTMLDivElement>(null);
  const compactResults = useRef<HTMLDivElement>(null);
  const [pageIndex, setPageIndex] = useState(0);
  const pageSize = readOnly ? 10 : tab === "history" ? 5 : 9;
  const [importOpen, setImportOpen] = useState(false);
  const [importPhase, setImportPhase] = useState<"preview" | "submit" | "receipt" | null>(null);
  const importing = importPhase !== null;
  const [importPreview, setImportPreview] = useState<ImportResultData | null>(null);
  const [importError, setImportError] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);
  const importBinding = useRef<{ csrf: string; requestId: string } | null>(null);
  const readyCount = importPreview?.rows.filter(row => row.state === "ready").length ?? 0;
  const [openedOrder, setDetailOrder] = useState<TradeOrder | null>(null);
  const detailOrder = openedOrder && (orders.find(order => order.id === openedOrder.id) ?? (loading ? openedOrder : null));
  const dragIndex = useRef<number | null>(null);
  const timeBtnRef = useRef<HTMLButtonElement>(null);
  const timeDragRef = useRef<{ pointerId: number; startX: number; startY: number; originDx: number; originDy: number; moved: boolean } | null>(null);
  const timeResizeRef = useRef<{ pointerId: number; startX: number; startY: number; originW: number; originH: number; moved: boolean } | null>(null);
  const managerScrollRef = useRef<number>(0);

  const columns = useMemo(() => normalizeOrderColumns(columnPrefs), [columnPrefs]);
  // 操作列（详情入口）始终展示，不参与隐藏；编辑/删除仅在传入回调时出现
  const visibleColumns = columns.filter((item) => item.visible || item.key === "actions");
  const manageColumns = columns.filter((item) => item.key !== "actions");
  // 各列按基准宽度占比分配（table-fixed）：隐藏任意列后其余列等比例自适应，不再挤压变形
  const totalColumnWidth = visibleColumns.reduce((sum, item) => sum + (ORDER_COLUMNS.find((column) => column.key === item.key)?.minWidth ?? 90), 0);

  async function handleCancel(order: TradeOrder) {
    if (order.apiManaged) return;
    if (!await appConfirm(`确认撤下这笔挂单？\n${order.name} · ${order.side === "buy" ? "买入" : "卖出"} ${order.qty} 股`, { title: "撤下挂单", danger: true })) return;
    try {
      const res = await fetch(`/api/v1/orders/${order.id}`, { method: "PATCH" });
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        showToast(data?.error || "撤单失败", "err");
        return;
      }
      showToast("已撤单", "ok");
      if (onRefresh) await onRefresh();
    } catch {
      showToast("撤单失败", "err");
    }
  }

  const markets = useMemo(() => {
    const orderMarkets = [...new Set(orders.map((order) => holdingAccountMarket(order).toUpperCase()))];
    return ["US", "HK", "CN", "JP", "KR", ...orderMarkets].filter((key, index, keys) => orderMarkets.includes(key) && keys.indexOf(key) === index);
  }, [orders]);

  const visibleOrders = useMemo(() => orders.filter((order) => {
    if (tab === "strategy") return false;
    if (tab === "today" ? !isOrderToday(order.tradedAt,order.market) : isOrderToday(order.tradedAt,order.market)) return false;
    if (marketFilter !== "ALL" && holdingAccountMarket(order).toUpperCase() !== marketFilter) return false;
    if (typeFilter !== "all" && orderTypeOf(order) !== typeFilter) return false;
    if (statusFilter !== "all" && order.status !== statusFilter) return false;
    if (timeFilter.mode !== "all" && timeFilter.start && timeFilter.end) {
      const key = orderDateKey(order.tradedAt,order.market);
      if (key < timeFilter.start || key > timeFilter.end) return false;
    }
    return true;
  }), [orders, tab, marketFilter, typeFilter, statusFilter, timeFilter]);

  const sortedOrders = useMemo(() => {
    if (!sort || !sort.key || sort.key === "actions") return visibleOrders;
    const valueOf = (order: TradeOrder): string | number => {
      switch (sort.key) {
        case "orderNo": return order.orderNo;
        case "status": return order.status;
        case "market": return marketMeta(order.market).label;
        case "code": return order.code;
        case "name": return order.name;
        case "side": return order.side;
        case "orderType": return orderTypeLabel(order);
        case "qty":
        case "filledQty": return order.qty;
        case "price":
        case "avgPrice": return order.price;
        case "currency": return currencyCode(order.market);
        case "tradedAt": return new Date(order.reviewedExecution?.sortAt ?? order.tradedAt).getTime();
        case "amount": return order.amount;
        case "triggerPrice": return order.triggerPrice ?? 0;
        case "remainingQty": return order.status === "pending" ? order.qty : 0;
        case "cancelledQty": return order.status === "cancelled" || order.status === "expired" ? order.qty : 0;
        case "validity": return validityLabel(order);
        case "session": return order.session || "";
        case "triggerStatus": return order.triggerStatus || "";
        case "rejectReason": return "";
        default: return 0;
      }
    };
    const direction = sort.dir === "asc" ? 1 : -1;
    return [...visibleOrders].sort((a, b) => {
      const left = valueOf(a);
      const right = valueOf(b);
      const result = typeof left === "string" && typeof right === "string"
        ? left.localeCompare(right, "zh-CN")
        : Number(left) - Number(right);
      return result * direction;
    });
  }, [visibleOrders, sort]);

  const toggleSort = (key: OrderColumnKey) => {
    setSort((current) => {
      if (!current || current.key !== key) return { key, dir: "asc" };
      return { key, dir: current.dir === "asc" ? "desc" : "asc" };
    });
  };

  // ---- 搜索（带联想） ----
  const searchKeyword = searchQuery.trim().toLowerCase();
  const searchedOrders = useMemo(() => {
    if (!searchKeyword) return sortedOrders;
    return sortedOrders.filter((order) => {
      const haystack = [order.code, order.name, order.orderNo, order.market, ...(order.relatedOrderNos ?? [])]
        .map((value) => String(value ?? "").toLowerCase())
        .join(" ");
      return haystack.includes(searchKeyword);
    });
  }, [sortedOrders, searchKeyword]);

  // 联想建议：基于输入框实时内容（未回车也联想），从当前筛选结果里提取 代码/名称/订单号 去重
  const inputKeyword = searchInput.trim().toLowerCase();
  const suggestions = useMemo(() => {
    if (!inputKeyword) return [] as Array<{ label: string; sub: string }>;
    const seen = new Set<string>();
    const out: Array<{ label: string; sub: string }> = [];
    for (const order of sortedOrders) {
      const code = String(order.code ?? "").toLowerCase();
      const name = String(order.name ?? "");
      const orderNumbers = [order.orderNo, ...(order.relatedOrderNos ?? [])].filter(Boolean);
      const candidates: Array<{ label: string; sub: string; key: string; match: string }> = [
        { label: order.code, sub: name, key: `code:${order.code.toUpperCase()}:${order.market}`, match: code },
        { label: name, sub: order.code, key: `name:${name}`, match: name.toLowerCase() },
        ...orderNumbers.map(orderNo => ({label: orderNo, sub: `${order.code} · ${name}`, key: `no:${orderNo}`, match: orderNo.toLowerCase()})),
      ];
      for (const candidate of candidates) {
        if (out.length >= 8) break;
        if (!candidate.match.includes(inputKeyword)) continue;
        if (seen.has(candidate.key)) continue;
        seen.add(candidate.key);
        out.push({ label: candidate.label, sub: candidate.sub });
      }
      if (out.length >= 8) break;
    }
    return out;
  }, [sortedOrders, inputKeyword]);

  // ---- 分页 ----
  const totalPages = Math.max(1, Math.ceil(searchedOrders.length / pageSize));
  const safePage = Math.min(pageIndex, totalPages - 1);
  function changePage(nextPage: number) {
    if (nextPage < 0 || nextPage >= totalPages || nextPage === safePage) return;
    setPageIndex(nextPage);
    if (readOnly) {
      compactResults.current?.scrollIntoView({ block: "start", behavior: "instant" });
      compactResults.current?.focus({ preventScroll: true });
    }
  }
  const pageOrders = useMemo(
    () => searchedOrders.slice(safePage * pageSize, safePage * pageSize + pageSize),
    [searchedOrders, safePage, pageSize]
  );
  useEffect(() => { if (readOnly && pageOrders.length) void ensureStockIcons(pageOrders); }, [pageOrders, readOnly]);
  // 筛选/搜索变化时回到第一页
  const prevSearch = useRef(searchKeyword);
  useEffect(() => {
    if (prevSearch.current !== searchKeyword) {
      prevSearch.current = searchKeyword;
      setPageIndex(0);
    }
  }, [searchKeyword]);
  // 其他筛选（tab/市场/类型/状态/时间/排序）变化也回第一页
  const prevFilters = useRef(`${tab}|${marketFilter}|${typeFilter}|${statusFilter}|${timeFilter.mode}|${timeFilter.start}|${timeFilter.end}|${sort?.key}|${sort?.dir}`);
  useEffect(() => {
    const key = `${tab}|${marketFilter}|${typeFilter}|${statusFilter}|${timeFilter.mode}|${timeFilter.start}|${timeFilter.end}|${sort?.key}|${sort?.dir}`;
    if (prevFilters.current !== key) {
      prevFilters.current = key;
      setPageIndex(0);
    }
  }, [tab, marketFilter, typeFilter, statusFilter, timeFilter, sort]);
  // 点击外部关闭联想
  useEffect(() => {
    if (!searchOpen) return;
    const onClick = (event: MouseEvent) => {
      if (searchRef.current && !searchRef.current.contains(event.target as Node)) setSearchOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, [searchOpen]);

  function resetFilters() {
    setMarketFilter("ALL");
    setTypeFilter("all");
    setStatusFilter("all");
    setTimeFilter(DEFAULT_TIME_FILTER);
    setTimeOpen(false);
    setTimePos(null);
    showToast("已重置全部筛选");
  }

  // 委托时间弹窗：fixed 定位 + 视口钳制（参考图 2——以按钮为锚点、左右不越界、优先向上）
  function openTimePicker() {
    const button = timeBtnRef.current;
    if (!button) return;
    const rect = button.getBoundingClientRect();
    const viewportW = window.innerWidth;
    const popupWidth = Math.min(680, viewportW - 16);
    const estimateHeight = timeFilter.mode === "custom" ? 460 : 110;
    const spaceBelow = window.innerHeight - rect.bottom;
    const spaceAbove = rect.top;
    const up = spaceBelow < estimateHeight + 20 && spaceAbove >= spaceBelow;
    const left = Math.max(8, Math.min(rect.left, viewportW - popupWidth - 8));
    const caretLeft = Math.max(18, Math.min(rect.left + rect.width / 2 - left, popupWidth - 18));
    setTimePos({
      left,
      up,
      bottom: up ? window.innerHeight - rect.top + 10 : undefined,
      top: up ? undefined : rect.bottom + 10,
      caretLeft
    });
    const saved = loadTimePopover();
    setTimeDrag(saved ? { dx: saved.dx, dy: saved.dy } : { dx: 0, dy: 0 });
    setTimeDragged(saved ? saved.dx !== 0 || saved.dy !== 0 : false);
    setTimeSize(saved ? { width: saved.width, height: saved.height } : { width: Math.min(680, window.innerWidth - 16), height: null });
    setTimeOpen(true);
  }

  // 位置 / 大小变化自动保存（拖动结束、缩放结束、关闭时）
  const saveTimePopover = useCallback(() => {
    try {
      localStorage.setItem(TIME_POPOVER_KEY, JSON.stringify({ width: timeSize.width, height: timeSize.height, dx: timeDrag.dx, dy: timeDrag.dy }));
    } catch {
      /* 存储失败忽略 */
    }
  }, [timeSize, timeDrag]);

  // 日历跟随页面上下滚动：fixed 定位下用滚动增量同步补偿，保持与锚点内容联动
  const lastScrollRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 });
  useEffect(() => {
    if (!timeOpen) return;
    lastScrollRef.current = { x: window.scrollX, y: window.scrollY };
    const onScroll = () => {
      const dx = window.scrollX - lastScrollRef.current.x;
      const dy = window.scrollY - lastScrollRef.current.y;
      lastScrollRef.current = { x: window.scrollX, y: window.scrollY };
      if (dx === 0 && dy === 0) return;
      setTimePos((pos) => pos ? {
        ...pos,
        left: pos.left - dx,
        bottom: pos.bottom != null ? pos.bottom + dy : undefined,
        top: pos.top != null ? pos.top - dy : undefined
      } : pos);
    };
    window.addEventListener("scroll", onScroll, true);
    return () => window.removeEventListener("scroll", onScroll, true);
  }, [timeOpen]);

  // 关闭时自动保存位置 / 大小
  useEffect(() => {
    if (!timeOpen) saveTimePopover();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timeOpen]);

  // 日历弹窗可拖动（K 线图设置面板同款交互）：手柄按下 → pointer capture → 移动更新偏移并钳制在视口内
  const beginTimeDrag = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    timeDragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originDx: timeDrag.dx,
      originDy: timeDrag.dy,
      moved: false
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const moveTimeDrag = (event: React.PointerEvent<HTMLDivElement>) => {
    const drag = timeDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true;
    setTimeDragged(true);
    setTimeDrag({ dx: drag.originDx + dx, dy: drag.originDy + dy });
  };
  const endTimeDrag = (event: React.PointerEvent<HTMLDivElement>) => {
    const drag = timeDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    timeDragRef.current = null;
    if (drag.moved) saveTimePopover();
  };

  // 日历可缩放（右下角手柄拖拽调整宽高，用户自由控制大小）
  const beginTimeResize = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    timeResizeRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originW: timeSize.width,
      originH: timeSize.height ?? 430,
      moved: false
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const moveTimeResize = (event: React.PointerEvent<HTMLDivElement>) => {
    const resize = timeResizeRef.current;
    if (!resize || resize.pointerId !== event.pointerId) return;
    const dx = event.clientX - resize.startX;
    const dy = event.clientY - resize.startY;
    if (!resize.moved && Math.hypot(dx, dy) < 4) return;
    resize.moved = true;
    const viewportW = window.innerWidth;
    const viewportH = window.innerHeight;
    const width = Math.max(360, Math.min(resize.originW + dx, viewportW - 16));
    const height = Math.max(260, Math.min(resize.originH + dy, viewportH - 16));
    setTimeSize({ width, height });
  };
  const endTimeResize = (event: React.PointerEvent<HTMLDivElement>) => {
    const resize = timeResizeRef.current;
    if (!resize || resize.pointerId !== event.pointerId) return;
    timeResizeRef.current = null;
    if (resize.moved) saveTimePopover();
  };

  const exportUrl = useMemo(() => {
    const params = new URLSearchParams({ scope: tab, accountMarket: marketFilter, type: typeFilter, status: statusFilter, calendarZone: Intl.DateTimeFormat().resolvedOptions().timeZone });
    if (timeFilter.mode !== "all") {
      const range = timeFilter.mode === "custom" ? { start: timeFilter.start, end: timeFilter.end } : timeRangeFor(timeFilter.mode);
      if (range.start) params.set("start", range.start);
      if (range.end) params.set("end", range.end);
    }
    if (recordId) params.set("recordId", recordId);
    return `/api/trading/history/export?${params.toString()}`;
  }, [tab, marketFilter, typeFilter, statusFilter, timeFilter, recordId]);

  async function copyOrderNo(order: TradeOrder) {
    const ok = await copyText(order.orderNo);
    if (ok) {
      setCopiedId(order.id);
      showToast("订单号已复制");
      window.setTimeout(() => setCopiedId((current) => (current === order.id ? null : current)), 1200);
    } else {
      showToast("复制失败，请手动选择订单号", "err");
    }
  }

  async function downloadExport(previous?: ExportRecord) {
    if (exporting) return;
    setExporting(true);
    try {
      const url = previous?.url ?? `${exportUrl}${exportDetail ? "&detail=1" : ""}`;
      const { csrf } = await platformRequest<{ csrf: string }>("/api/fire/session", { headers: accountReadHeaders(ownerId) });
      const response = await fetch(url, { cache: "no-store", headers: { ...accountReadHeaders(ownerId), "x-csrf-token": csrf } });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(data?.message || "导出失败");
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = /filename\*=UTF-8''([^;]+)/.exec(disposition);
      const fileName = match ? decodeURIComponent(match[1]) : `订单导出-${tab === "today" ? "当日" : "历史"}-${localIso(new Date())}.xlsx`;
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = fileName;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
      const record: ExportRecord = {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        range: previous?.range ?? `${timeFilter.mode === "all" ? (tab === "today" ? "当日" : "历史") : timeDisplay(timeFilter).replace("委托时间:", "")} · ${marketFilter === "ALL" ? "全部市场" : marketMeta(marketFilter).label} · ${typeFilter === "all" ? "全部类型" : typeFilter === "stock" ? "股票" : "ETF"} · ${statusFilter === "all" ? "全部状态" : STATUS_LABEL[statusFilter] ?? "其他"}`,
        status: "成功",
        fileName,
        time: new Date().toLocaleString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }),
        size: blob.size >= 1024 ? `${(blob.size / 1024).toFixed(1)} KB` : `${blob.size} B`,
        url
      };
      const next = [record, ...recentExports].slice(0, 20);
      setRecentExports(next);
      try { localStorage.setItem(`${EXPORT_HISTORY_KEY}:${ownerId}`, JSON.stringify(next)); } catch { /* 忽略存储失败 */ }
      showToast("订单已导出");
    } catch (error) {
      showToast(error instanceof Error ? error.message : "导出失败", "err");
    } finally {
      setExporting(false);
    }
  }

  async function previewImport(file: File) {
    if (importing) return;
    setImportPhase("preview");
    setImportError("");
    setImportPreview(null);
    importBinding.current = null;
    try {
      const { csrf } = await platformRequest<{ csrf: string }>("/api/fire/session", { headers: accountReadHeaders(ownerId) });
      const form = new FormData();
      form.append("file", file);
      const data = await platformRequest<ImportResultData>("/api/trading/history/import/preview", {
        method: "POST", headers: { ...accountReadHeaders(ownerId), "x-csrf-token": csrf }, body: form,
      });
      if (!data.dryRun || !data.previewId || !Array.isArray(data.rows)) throw new Error("未取得有效订单预览");
      importBinding.current = { csrf, requestId: clientRequestId() };
      setImportPreview(data);
    } catch (error) {
      setImportError(error instanceof Error ? error.message : "导入预览失败");
    } finally {
      setImportPhase(null);
    }
  }

  async function confirmImport() {
    const binding = importBinding.current;
    if (importing || !importPreview?.dryRun || !readyCount || !binding) return;
    setImportPhase("submit");
    setImportError("");
    const headers = { ...accountReadHeaders(ownerId), "x-csrf-token": binding.csrf };
    try {
      let data: ImportResultData;
      try {
        data = await platformRequest<ImportResultData>("/api/trading/history/import/submissions", {
          method: "POST", headers: { ...headers, "Content-Type": "application/json" },
          body: JSON.stringify({ previewId: importPreview.previewId, requestId: binding.requestId, confirm: true }),
        });
      } catch (error) {
        if (error instanceof PlatformRequestError && error.status && error.status < 500) {
          if ([401, 403, 409].includes(error.status)) importBinding.current = null;
          throw error;
        }
        // A lost submit response may already have committed this exact request.
        setImportPhase("receipt");
        try {
          data = await platformRequest<ImportResultData>(`/api/trading/history/import/operations/${binding.requestId}`, { headers });
        } catch { throw error; }
      }
      setImportPreview(data);
      showToast(`已导入 ${data.imported} 笔订单`);
      window.dispatchEvent(new Event("fire:orders-updated"));
      if (onRefresh) void Promise.resolve().then(onRefresh).catch(() => showToast("订单已导入，请刷新列表", "err"));
    } catch (error) {
      setImportError(error instanceof Error ? error.message : "导入失败");
    } finally {
      setImportPhase(null);
    }
  }

  async function onPickImportFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    await previewImport(file);
  }

  const updateColumns = (next: OrderColumnPref[], message?: string) => {
    setColumnPrefs(normalizeOrderColumns(next));
    if (message) showToast(message);
  };
  const toggleColumn = (index: number) => {
    const next = manageColumns.map((item, i) => i === index ? { ...item, visible: !item.visible } : item);
    const visibleCount = next.filter((item) => item.visible).length;
    if (visibleCount === 0) return showToast("至少保留一列", "err");
    updateColumns(next, "列显示设置已自动保存");
  };
  const toggleAllColumns = () => {
    const allVisible = manageColumns.every((item) => item.visible);
    if (allVisible) {
      updateColumns(manageColumns.map((item) => ({ ...item, visible: item.key === "orderNo" })), "已仅保留订单号列");
      return;
    }
    updateColumns(manageColumns.map((item) => ({ ...item, visible: true })), "已显示全部订单列");
  };
  const dropColumn = (to: number) => {
    if (dragIndex.current === null) return;
    const from = dragIndex.current;
    dragIndex.current = null;
    if (from === to) return;
    const next = [...manageColumns];
    const [moved] = next.splice(from, 1);
    next.splice(to, 0, moved);
    updateColumns(next, "拖动成功，订单列顺序已保存");
  };

  const renderCell = (order: TradeOrder, key: OrderColumnKey) => {
    const meta = marketMeta(order.market);
    const currency = meta.currency;
    switch (key) {
      case "orderNo":
        if (!order.orderNo) return <span className="text-muted">—</span>;
        return (
          <button
            type="button"
            onClick={() => void copyOrderNo(order)}
            title="点击复制订单号"
            className={`group inline-flex min-w-0 max-w-full items-center gap-1.5 font-mono tabular-nums transition-colors ${
              copiedId === order.id ? "text-brand-deep dark:text-[#8ec2ff]" : "text-muted hover:text-ink"
            }`}
          >
            <span className="truncate">{order.orderNo || "—"}</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-3 w-3 flex-none opacity-0 transition-opacity group-hover:opacity-100">
              <rect x="9" y="9" width="12" height="12" rx="2" />
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
            </svg>
          </button>
        );
      case "status":
        return (
          <span className={`inline-flex items-center gap-1.5 text-xs font-semibold ${
            order.status === "filled" ? "text-down dark:text-[#4fd6a8]" :
            order.status === "pending" ? "text-[#3297f6] dark:text-[#6cb6ff]" : order.status === "imported_suspended" ? "text-muted" :
            "text-up dark:text-[#ff8a8a]"
          }`}>
            <span className={`flex h-4 w-4 flex-none items-center justify-center rounded-full ${order.status === "imported_suspended" ? "text-muted" : "text-white"} ${
              order.status === "filled" ? "bg-down" :
              order.status === "pending" ? "bg-[#3297f6]" : order.status === "imported_suspended" ? "bg-bg-gray" : "bg-up"
            }`}>
              <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" className="h-2.5 w-2.5">
                {order.status === "filled"
                  ? <path d="m2.5 6.4 2.4 2.4 4.7-5.4" />
                  : order.status === "pending"
                    ? <><path d="M6 3v3.4l2 1.4" /><circle cx="6" cy="6" r="3.4" strokeWidth="1.6" /></>
                    : order.status === "imported_suspended" ? <path d="M4 3v6M8 3v6" /> : <path d="M3 3l6 6M9 3l-6 6" />}
              </svg>
            </span>
            {orderStatusLabel(order)}
          </span>
        );
      case "market":
        return (
          <span className="inline-flex items-center gap-1.5">
            <MarketIcon market={order.market} size={15} />
            {meta.label}
          </span>
        );
      case "code":
        return <span className="inline-flex items-center gap-1.5"><span className="font-mono font-semibold text-ink">{order.code}</span><StockConnectBadge variant="label" market={order.market} accountMarket={order.accountMarket} /></span>;
      case "name": {
        const icon = stockIcons[`${order.market.toUpperCase()}:${order.code.toUpperCase()}`];
        return (
          <span className="inline-flex min-w-0 max-w-full items-center gap-2">
            <span className="relative flex-none">
              {icon ? <img src={icon} alt="" className="h-6 w-6 rounded-full object-cover" /> : <span className="flex h-6 w-6 items-center justify-center rounded-full bg-bg-gray text-[11px] font-bold text-muted">{order.name.slice(0, 1)}</span>}
              <EtfDoubleBadge market={order.market} code={order.code} name={order.name} />
            </span>
            <span className="truncate font-medium text-ink" title={order.name}>{order.name}</span>
          </span>
        );
      }
      case "side":
        return (
          <span className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-bold ${
            order.side === "buy" ? "bg-up-bg text-up" : order.side === "sell" ? "bg-down-bg text-down" : "bg-bg-gray text-muted"
          }`}>
            {orderSideLabel(order)}
          </span>
        );
      case "orderType": return <span className="text-muted">{orderTypeLabel(order)}</span>;
      case "qty": return <span className="tabular-nums text-ink">{fmtQty(order.qty)}</span>;
      case "price": return <span className="tabular-nums text-ink">{order.reviewedExecution ? "—" : fmtPrice(order.price, currency, order.market)}</span>;
      case "triggerPrice": return <span className="tabular-nums text-faint">{order.triggerPrice != null ? fmtPrice(order.triggerPrice, currency, order.market) : "—"}</span>;
      case "currency": return <span className="font-mono text-muted">{currencyCode(order.market)}{order.settlementCurrency && <small className="block">结算 {order.settlementCurrency} {order.settlementAmount?.toFixed(2)}</small>}</span>;
      case "tradedAt": return <span className="block truncate tabular-nums text-muted" title={executionTimeLabel(order)}>{executionTimeLabel(order)}</span>;
      case "avgPrice": return <span className="tabular-nums text-ink">{order.status === "imported_suspended" ? "—" : fmtPrice(order.price, currency, order.market)}</span>;
      case "filledQty": return (
        <span className="inline-flex items-center justify-end gap-1.5 tabular-nums">
          <span className={`h-1.5 w-1.5 flex-none rounded-full ${order.status === "filled" ? "bg-down" : order.status === "pending" ? "bg-[#3297f6]" : order.status === "imported_suspended" ? "bg-bg-gray" : "bg-up"}`} />
          <span className={order.status === "filled" ? "text-ink" : "text-muted"}>{order.status === "filled" ? fmtQty(order.qty) : order.status === "imported_suspended" ? "—" : "0"}</span>
        </span>
      );
      case "amount": return <span className="font-semibold tabular-nums text-ink">{order.status === "imported_suspended" ? "—" : fmtMoney(order.amount, currency)}</span>;
      case "remainingQty": return <span className="tabular-nums text-muted">{order.status === "pending" ? fmtQty(order.qty) : "0"}</span>;
      case "cancelledQty": return <span className="tabular-nums text-muted">{order.status === "cancelled" || order.status === "expired" ? fmtQty(order.qty) : "0"}</span>;
      case "validity": return <span className="text-muted">{validityLabel(order)}</span>;
      case "session": return <span className="text-muted">{order.session || (order.reviewedExecution ? "—" : "盘中+盘前盘后")}</span>;
      case "triggerStatus": return <span className="text-muted">{order.triggerStatus || "—"}</span>;
      case "rejectReason": return <span className="text-faint">—</span>;
      case "actions":
        return (
          <div className="flex w-full items-center gap-1">
            <span className="inline-flex shrink-0 items-center gap-1">
              {!readOnly && order.status === "pending" && !order.apiManaged && (
                <IconButton size="sm" framed
                  type="button"
                  onClick={() => void handleCancel(order)}
                  title="撤单"
                  label="撤单"
                  className=""
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5">
                    <path d="M4 8h16" /><path d="M6 8l1 12h10l1-12" /><path d="M9 8V6a2 2 0 0 1 4 0v2" />
                  </svg>
                </IconButton>
              )}
              <IconButton size="sm" framed
                type="button"
                onClick={() => setDetailOrder(order)}
                title="查看订单详情"
                label="查看订单详情"
                className=""
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" className="h-3.5 w-3.5">
                  <path d="M9 5h11M9 10h11M9 15h11M9 20h11" /><path d="M4 5h1M4 10h1M4 15h1M4 20h1" />
                </svg>
              </IconButton>
            </span>
            <span className="flex min-w-0 items-center gap-1 overflow-hidden pl-1">
              {(order.apiManaged || order.historyLocked) && <span className="truncate text-[11px] text-muted" title={order.executionModel === "source_registered_history" ? "原始迁入记录" : order.apiManaged ? "在 App 中管理此订单" : "此证券包含 App 成交回执，保留历史记录"}>{order.apiManaged ? "App 订单" : "只读"}</span>}
              {onEdit && !order.apiManaged && !order.historyLocked && <Capsule variant="ghost" size="sm" type="button" onClick={() => onEdit(order)} className="">编辑</Capsule>}
              {onDelete && !order.apiManaged && !order.historyLocked && (
                <Capsule variant="ghost" size="sm" type="button" disabled={deletingId === order.id} onClick={() => onDelete(order)} className="text-down disabled:opacity-50">
                  {deletingId === order.id ? "删除中…" : <DeleteIcon size={13} />}
                </Capsule>
              )}
            </span>
          </div>
        );
      default: return null;
    }
  };

  function compactRow(order: TradeOrder) {
    const date = executionTimeLabel(order);
    const [orderDay, clock, zone] = date.split(" ");
    const today = tab === "today";
    const icon = stockIcons[`${order.market.toUpperCase()}:${order.code.toUpperCase()}`];
    const side = orderSideLabel(order);
    const status = orderStatusLabel(order);
    const limitPrice = order.orderPrice === undefined
      ? (order.executionModel === "source_registered_history" ? null : order.price) : order.orderPrice;
    const price = order.reviewedExecution && !today ? order.executedPrice : limitPrice;
    const filled = order.filledQty ?? (order.status === "filled" ? order.qty : null);
    return <button className={`${styles.orderQueryRow} ${styles.queryRow}`} type="button" key={order.id} aria-label={`查看 ${order.name} 订单详情`}
      onClick={event => { event.currentTarget.focus({ preventScroll: true }); setDetailOrder(order); }}>
      <span className={styles.orderQueryIdentity}>
        <span className="relative flex-none">
          <SafeAssetImage src={icon} className="h-6 w-6 rounded-full object-cover"
            fallback={<span className={styles.orderQueryIcon}>{order.name.slice(0, 1)}</span>} />
          <EtfDoubleBadge market={order.market} code={order.code} name={order.name} className="!-bottom-1 !h-3.5 !w-3.5 !text-[7px]" />
        </span>
        <span className="min-w-0"><strong className={styles.orderQueryName} title={order.name}>{order.name}</strong><small className="block truncate"><span className={styles.orderMarket}>{order.market}</span> {order.code}</small></span>
      </span>
      {today ? <>
        <span>{fmtTradePrice(price)}<small>{fmtTradePrice(quotes?.[order.recordId]?.price)}</small></span>
        <span>{fmtQty(order.qty)}<small>{fmtQty(filled ?? "")}</small></span>
        <span><b className={order.side === "buy" ? styles.orderBuy : order.side === "sell" ? styles.orderSell : undefined}>{side}</b><small>{status}</small></span>
      </> : <>
        <span>{fmtQty(order.qty)}<small>{fmtTradePrice(price)}</small></span>
        <span><b className={order.side === "buy" ? styles.orderBuy : order.side === "sell" ? styles.orderSell : undefined}>{side}</b><small>{status}</small></span>
        <time dateTime={order.tradedAt}>{clock ? orderDay.replaceAll("/", ".") : orderDay || "—"}
          {clock && <small><span>{clock}</span>{zone && <> <span>{zone}</span></>}</small>}
        </time>
      </>}
    </button>;
  }

  const statusControl = (
    <FilterSelect
      compact={readOnly}
      display={readOnly ? (statusFilter === "all" ? "全部" : STATUS_LABEL[statusFilter])
        : statusFilter === "all" ? "订单状态" : `订单状态:${STATUS_LABEL[statusFilter] ?? "其他"}`}
      value={statusFilter}
      highlight={statusFilter !== "all"}
      options={[
        { value: "all", label: "全部" },
        { value: "filled", label: "已成交" },
        { value: "pending", label: "待成交" },
        { value: "cancelled", label: "已撤销" },
        { value: "expired", label: "已失效" }
      ]}
      onSelect={(value) => setStatusFilter(value as StatusFilter)}
    />
  );

  const Wrapper = bare ? "div" : "section";
  return (
    <Wrapper role={readOnly && bare ? "region" : undefined} aria-label={readOnly ? "订单列表" : undefined}
      className={readOnly ? `${styles.archivedOrders} ${styles.orderCard}` : bare ? "overflow-hidden" : "card overflow-hidden"}>
      <div className={`${styles.orderToolbar} trade-orders-toolbar flex flex-wrap items-center justify-between gap-3 border-b border-edge px-5 py-3.5`}>
        <div className={`${styles.orderTabs} flex items-center gap-5`}>
          {([["today", "当日订单"], ["history", "历史订单"], ["strategy", "策略订单"]] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setTab(key)}
              aria-pressed={tab === key}
              className={`relative px-0.5 pb-2.5 text-sm font-semibold transition-colors ${
                tab === key ? "text-ink dark:text-white" : "text-muted hover:text-ink"
              }`}
            >
              {label}
              {tab === key && <span className={styles.orderTabLine} />}
            </button>
          ))}
        </div>
        <div className={`${styles.orderTools} ${readOnly ? "" : "trade-orders-actions"} flex items-center gap-2`}>
          <div ref={searchRef} className={`relative ${styles.orderSearch}`}>
            <div className={`relative ${readOnly ? styles.orderQuerySearchField : ""}`}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint">
                <circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" />
              </svg>
              <input
                value={searchInput}
                onChange={(event) => {
                  // 输入即实时过滤（searchQuery 同步），回车/点击联想仅用于收尾与关闭下拉
                  setSearchInput(event.target.value);
                  setSearchQuery(event.target.value);
                  setSearchOpen(true);
                }}
                onFocus={() => setSearchOpen(true)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    setSearchQuery(event.currentTarget.value);
                    setPageIndex(0);
                    setSearchOpen(false);
                  } else if (event.key === "Escape") {
                    setSearchQuery("");
                    setSearchInput("");
                    setSearchOpen(false);
                  }
                }}
                placeholder="搜索证券名称或代码"
                aria-label="搜索证券名称或代码"
                className={readOnly ? styles.orderQueryInput
                  : "h-8 w-[180px] rounded-[9px] border border-edge bg-white pl-8 pr-2.5 text-xs text-ink placeholder:text-faint transition-colors focus:border-edge-strong dark:border-white/10 dark:bg-[#1c222d] dark:text-white"}
              />
              {searchInput && (
                <IconButton size="sm"
                  type="button"
                  onClick={() => { setSearchQuery(""); setSearchInput(""); setSearchOpen(false); }}
                  label="清除搜索"
                  className="absolute right-1 top-1/2 -translate-y-1/2"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" className="h-3 w-3"><path d="M18 6 6 18" /><path d="m6 6 12 12" /></svg>
                </IconButton>
              )}
            </div>
            {searchOpen && inputKeyword && suggestions.length > 0 && (
              <div className="absolute left-0 right-0 top-full z-50 mt-1 overflow-hidden rounded-[10px] border border-edge-strong bg-white py-1 shadow-pop dark:border-white/10 dark:bg-[#1c222d]">
                {suggestions.map((suggestion, index) => (
                  <button
                    key={`${suggestion.label}:${index}`}
                    type="button"
                    onClick={() => {
                      setSearchQuery(suggestion.label);
                      setSearchInput(suggestion.label);
                      setPageIndex(0);
                      setSearchOpen(false);
                    }}
                    className="flex w-full items-baseline justify-between gap-3 px-3 py-1.5 text-left text-xs transition-colors hover:bg-bg-gray dark:hover:bg-white/10"
                  >
                    <span className="min-w-0 truncate font-medium text-ink">{suggestion.label}</span>
                    <span className="min-w-0 flex-1 truncate text-right text-[11px] text-faint">{suggestion.sub}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
          {!readOnly && tab !== "strategy" && <span className="text-xs text-muted">{searchedOrders.length} 笔</span>}
          {onRefresh && tab !== "strategy" && <RefreshButton onClick={() => void onRefresh()} title="刷新订单" busy={readOnly && loading} className={readOnly ? styles.orderQueryRefresh : undefined} />}
          {onDownloadJSON && tab === "history" && <IconButton framed size="sm" label="下载订单 JSON" title="下载订单 JSON"
            disabled={downloadingJSON} onClick={() => void onDownloadJSON()}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4" aria-hidden="true">
              <path d="M12 3v12m0 0 4-4m-4 4-4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
            </svg>
          </IconButton>}
          {!readOnly && tab !== "strategy" && <>
          <button
            type="button"
            onClick={() => setExportOpen(true)}
            title="导出订单（xlsx）"
            className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-edge-strong bg-white px-2.5 text-xs font-semibold text-muted shadow-sm transition-all duration-200 hover:-translate-y-px hover:bg-brand-hover hover:text-ink active:scale-[.97] dark:bg-[#1c222d] dark:text-white dark:hover:bg-white/10"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5">
              <path d="M12 3v12m0 0 4-4m-4 4-4-4" />
              <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
            </svg>
            导出
          </button>
          <button
            type="button"
            onClick={() => {
              setImportPreview(null);
              setImportError("");
              setImportOpen(true);
            }}
            title="导入券商订单（xlsx）"
            className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-edge-strong bg-white px-2.5 text-xs font-semibold text-muted shadow-sm transition-all duration-200 hover:-translate-y-px hover:bg-brand-hover hover:text-ink active:scale-[.97] dark:bg-[#1c222d] dark:text-white dark:hover:bg-white/10"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5">
              <path d="M12 15V3m0 0 4 4m-4-4-4 4" />
              <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
            </svg>
            导入
          </button>
          <button
            type="button"
            onClick={() => setColumnManagerOpen(true)}
            title="显示与排序订单列"
            aria-label="显示与排序订单列"
            className="inline-flex h-8 w-8 flex-none items-center justify-center rounded-[9px] border border-edge-strong bg-white text-muted shadow-sm transition-all duration-200 hover:-translate-y-px hover:bg-brand-hover hover:text-ink active:scale-[.97] dark:bg-[#1c222d] dark:text-white dark:hover:bg-white/10"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4">
              <path d="M4 5h16l-6.35 7.15v5.25l-3.3 1.65v-6.9L4 5Z" />
            </svg>
          </button>
          </>}
        </div>
      </div>

      {readOnly && tab !== "strategy" && <div className={styles.orderFilters}>
        {statusControl}
        <IconButton size="sm" type="button" label="订单筛选" aria-expanded={showQueryFilters}
          data-filtered={marketFilter !== "ALL" || typeFilter !== "all" || timeFilter.mode !== "all"}
          className={styles.orderFilterButton} onClick={() => { setShowQueryFilters(value => !value); setTimeOpen(false); }}>
          <IconFilter size={15} />
        </IconButton>
      </div>}
      {tab !== "strategy" && (!readOnly || showQueryFilters) && <div className={`${styles.advancedOrderFilters} flex flex-wrap items-center gap-2.5 border-b border-edge px-5 py-2.5`}>
        <FilterSelect
          display={marketFilter === "ALL" ? "市场" : `市场:${marketMeta(marketFilter).label}`}
          value={marketFilter}
          highlight={marketFilter !== "ALL"}
          options={[
            { value: "ALL", label: "全部" },
            ...markets.map((key) => ({ value: key, label: marketMeta(key).label, icon: <MarketIcon market={key} size={14} /> }))
          ]}
          onSelect={setMarketFilter}
        />
        <FilterSelect
          display={typeFilter === "all" ? "标的类型" : `标的类型:${typeFilter === "stock" ? "股票" : "ETF"}`}
          value={typeFilter}
          highlight={typeFilter !== "all"}
          options={[
            { value: "all", label: "全部" },
            { value: "stock", label: "股票" },
            { value: "etf", label: "ETF" }
          ]}
          onSelect={(value) => setTypeFilter(value as OrderTypeFilter)}
        />
        {!readOnly && statusControl}
        <div className="relative">
          <button
            ref={timeBtnRef}
            type="button"
            onClick={() => (timeOpen ? setTimeOpen(false) : openTimePicker())}
            aria-expanded={timeOpen}
            className={`inline-flex h-8 items-center gap-1.5 rounded-[9px] border px-3 text-xs font-medium transition-colors ${
              timeOpen || timeFilter.mode !== "all"
                ? "border-[#3297f6] bg-[#3297f6]/5 text-[#3297f6] dark:bg-[#3297f6]/10 dark:text-[#8ec2ff]"
                : "border-edge bg-white text-ink hover:bg-brand-hover dark:border-white/10 dark:bg-[#1c222d] dark:text-white dark:hover:bg-white/10"
            }`}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-3.5 w-3.5">
              <path d="M4 5h16M7 3v4m10-4v4M5 9h14v11H5z" /><path d="m9 14 2 2 4-5" />
            </svg>
            <span>{timeDisplay(timeFilter)}</span>
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className={`h-3 w-3 opacity-70 transition-transform ${timeOpen ? "rotate-180" : ""}`}>
              <path d="m5 7 5 5 5-5" />
            </svg>
          </button>
          {timeOpen && timePos && (
            <>
              <div className="fixed inset-0 z-30" onClick={() => setTimeOpen(false)} />
              <div
                style={{
                  left: Math.max(8, Math.min(timePos.left + timeDrag.dx, window.innerWidth - timeSize.width - 8)),
                  width: timeSize.width,
                  height: timeSize.height ?? undefined,
                  bottom: timePos.up && timePos.bottom != null ? Math.max(8, Math.min(timePos.bottom - timeDrag.dy, window.innerHeight - 8)) : undefined,
                  top: timePos.up || timePos.top == null ? undefined : Math.max(8, Math.min(timePos.top + timeDrag.dy, window.innerHeight - 8)),
                  maxHeight: timePos.up && timePos.bottom != null ? Math.max(180, window.innerHeight - timePos.bottom - 6) : undefined
                }}
                className="fixed z-40 overflow-y-auto rounded-2xl border border-edge-strong bg-white p-4 shadow-2xl dark:border-white/10 dark:bg-[#1b2029]"
              >
                {!timeDragged && (timePos.up ? (
                  <span className="absolute -bottom-[5px] z-10 h-2.5 w-2.5 rotate-45 border-b border-r border-edge-strong bg-white dark:border-white/10 dark:bg-[#1b2029]" style={{ left: timePos.caretLeft - 5 }} />
                ) : (
                  <span className="absolute -top-[5px] z-10 h-2.5 w-2.5 rotate-45 border-l border-t border-edge-strong bg-white dark:border-white/10 dark:bg-[#1b2029]" style={{ left: timePos.caretLeft - 5 }} />
                ))}
                <div
                  onPointerDown={beginTimeDrag}
                  onPointerMove={moveTimeDrag}
                  onPointerUp={endTimeDrag}
                  onPointerCancel={endTimeDrag}
                  className="mb-2 flex cursor-grab touch-none select-none items-center justify-center gap-1 py-0.5 text-muted transition-colors hover:text-ink active:cursor-grabbing"
                  title="拖动移动日历"
                >
                  <svg viewBox="0 0 24 24" fill="currentColor" className="h-4 w-4"><circle cx="8" cy="6" r="1.3" /><circle cx="16" cy="6" r="1.3" /><circle cx="8" cy="12" r="1.3" /><circle cx="16" cy="12" r="1.3" /><circle cx="8" cy="18" r="1.3" /><circle cx="16" cy="18" r="1.3" /></svg>
                </div>
                <div
                  onPointerDown={beginTimeResize}
                  onPointerMove={moveTimeResize}
                  onPointerUp={endTimeResize}
                  onPointerCancel={endTimeResize}
                  className="absolute bottom-0 right-0 z-10 h-6 w-6 cursor-nwse-resize touch-none select-none text-faint opacity-50 transition-opacity hover:opacity-100"
                  title="拖动调整日历大小"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" className="absolute bottom-1 right-1 h-3.5 w-3.5">
                    <path d="m20 8-12 12M20 20h-9" />
                  </svg>
                </div>
                <div className="mb-3 flex flex-wrap items-center gap-1.5">
                  {([["all", "全部"], ["today", "当日"], ["7d", "近7天"], ["30d", "近30天"], ["1y", "近1年"], ["custom", "自定义"]] as const).map(([mode, label]) => {
                    const active = timeFilter.mode === mode;
                    return (
                      <button aria-pressed={active}
                        key={mode}
                        type="button"
                        onClick={() => {
                          if (mode === "custom") {
                            setTimeDraft({ start: timeFilter.start, end: timeFilter.end });
                            setTimeFilter({ mode: "custom", ...timeRangeFor("all") });
                          } else {
                            setTimeFilter({ mode, ...timeRangeFor(mode) });
                            setTimeOpen(false);
                          }
                        }}
                        className={`rounded-full border px-3 py-1.5 text-xs font-semibold transition-colors ${
                          active
                            ? "border-[#3297f6] bg-[#3297f6]/10 text-[#3297f6]"
                            : "border-edge text-muted hover:bg-bg-gray hover:text-ink dark:hover:bg-white/5"
                        }`}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
                {timeFilter.mode === "custom" && (
                  <>
                    <div className="mb-3 flex items-center justify-between">
                      <IconButton size="sm" framed
                        type="button"
                        onClick={() => setTimeMonth((value) => shiftMonth(value, -1))}
                        className=""
                        label="上个月"
                      >
                        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4"><path d="m12 15-5-5 5-5" /></svg>
                      </IconButton>
                      <strong className="text-sm">选择委托时间区间</strong>
                      <IconButton size="sm" framed
                        type="button"
                        onClick={() => setTimeMonth((value) => shiftMonth(value, 1))}
                        className=""
                        label="下个月"
                      >
                        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4"><path d="m8 5 5 5-5 5" /></svg>
                      </IconButton>
                    </div>
                    <div className="grid gap-5 md:grid-cols-2">
                      {[timeMonth, shiftMonth(timeMonth, 1)].map((month) => {
                        const first = new Date(month);
                        first.setDate(1 - first.getDay());
                        const days = Array.from({ length: 42 }, (_, index) => {
                          const value = new Date(first);
                          value.setDate(first.getDate() + index);
                          return value;
                        });
                        return (
                          <div key={month.getTime()} className="min-w-0 flex-1">
                            <h4 className="mb-3 text-center text-sm font-bold">{month.getFullYear()} 年 {month.getMonth() + 1} 月</h4>
                            <div className="grid grid-cols-7 gap-1 border-b border-edge pb-2 text-center text-[11px] font-semibold text-muted">{WEEKDAYS.map((day) => <span key={day}>周{day}</span>)}</div>
                            <div className="mt-2 grid grid-cols-7 gap-1">
                              {days.map((date) => {
                                const key = localIso(date);
                                const inMonth = date.getMonth() === month.getMonth();
                                const edge = key === timeDraft.start || key === timeDraft.end;
                                const between = Boolean(timeDraft.start && timeDraft.end && key > timeDraft.start && key < timeDraft.end);
                                const isToday = key === localIso(new Date());
                                return (
                                  <button
                                    key={key}
                                    type="button"
                                    onClick={() => setTimeDraft((current) => !current.start || current.end ? { start: key, end: "" } : key < current.start ? { start: key, end: current.start } : { start: current.start, end: key })}
                                    className={`relative flex aspect-square min-h-8 items-center justify-center rounded-lg text-xs transition-colors ${
                                      edge ? "bg-[#3297f6] font-bold text-white" : between ? "bg-[#3297f6]/15 text-ink" : inMonth ? "text-ink hover:bg-bg-gray" : "text-faint hover:bg-bg-gray"
                                    }`}
                                  >
                                    {date.getDate()}{isToday && !edge && <i className="absolute bottom-1 h-1 w-1 rounded-full bg-[#3297f6]" />}
                                  </button>
                                );
                              })}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                    <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-edge pt-3">
                      <span className="text-xs text-muted">{timeDraft.start ? timeDraft.start.slice(5).replace("-", "/") : "开始日期"} — {timeDraft.end ? timeDraft.end.slice(5).replace("-", "/") : "结束日期"}</span>
                      <div className="flex gap-2">
                        <button type="button" onClick={() => { setTimeDraft({ start: "", end: "" }); setTimeFilter(DEFAULT_TIME_FILTER); setTimeOpen(false); }} className="rounded-lg border border-edge px-3 py-1.5 text-xs text-muted hover:bg-bg-gray">清除</button>
                        <button type="button" disabled={!timeDraft.start || !timeDraft.end} onClick={() => { setTimeFilter({ mode: "custom", ...timeDraft }); setTimeOpen(false); }} className="rounded-lg border border-edge-strong bg-white px-3 py-1.5 text-xs font-semibold text-ink disabled:opacity-40 dark:bg-[#252c39]">应用区间</button>
                      </div>
                    </div>
                  </>
                )}
              </div>
            </>
          )}
        </div>
        <button
          type="button"
          onClick={resetFilters}
          title="重置"
          aria-label="重置筛选"
          className="ml-auto inline-flex h-8 w-8 flex-none items-center justify-center rounded-[9px] border border-edge bg-white text-muted transition-colors hover:border-edge-strong hover:text-ink dark:border-white/10 dark:bg-[#1c222d] dark:text-white/70 dark:hover:text-white"
        >
          <IconFilterOff size={16} stroke={1.8} aria-hidden="true" />
        </button>
      </div>}

      {tab === "strategy" ? (
        <p className="px-5 py-12 text-center text-sm text-muted">股票定投策略保存在 App 本机，Fire 暂无可读取的策略。</p>
      ) : loading && orders.length === 0 ? (
        <div className="py-14 text-center text-sm text-faint">正在加载订单…</div>
      ) : searchedOrders.length === 0 ? (
        <div className="py-16 text-center text-sm text-muted">
          {searchKeyword ? "没有匹配的订单（试试代码/名称/订单号）" : tab === "today" ? "当日暂无订单" : "暂无历史订单"}
          {(marketFilter !== "ALL" || statusFilter !== "all") && "（可调整上方筛选查看全部）"}
        </div>
      ) : (
        <>
        <div ref={compactResults} role={readOnly ? "region" : undefined} aria-label={readOnly ? "订单结果" : undefined}
          tabIndex={readOnly ? -1 : undefined} className={styles.compactOrders} data-tab={tab}>
          <div className={styles.orderQueryColumns} aria-hidden="true">
            {(tab === "today" ? ["名称/代码", "委托/现价", "总量/已成", "方向/状态"]
              : ["名称/代码", "总量/委托", "方向/状态", "时间"]).map(label => <span key={label}>{label}</span>)}
          </div>
          {pageOrders.map(compactRow)}
        </div>
        <div className={`orders-scroll ${styles.desktopOrders}`}>
          <table className="w-full table-fixed whitespace-nowrap text-xs" style={{ minWidth: `${totalColumnWidth + 8}px` }}>
            <thead>
              <tr className="bg-bg-gray text-[11px] font-semibold text-muted dark:bg-white/5">
                {visibleColumns.map((item) => {
                  const column = ORDER_COLUMNS.find((c) => c.key === item.key)!;
                  const active = sort?.key === item.key;
                  return (
                    <th key={item.key} style={{ width: column.minWidth }} className={`overflow-hidden px-3 py-2.5 ${column.align === "right" ? "text-right" : column.align === "center" ? "text-center" : "text-left"}`}>
                      {column.sortable ? (
                        <button
                          type="button"
                          onClick={() => toggleSort(item.key)}
                          title="点击排序"
                          className={`inline-flex select-none items-center gap-1 transition-colors ${
                            column.align === "right" ? "flex-row-reverse" : ""
                          } ${active ? "text-ink dark:text-white" : "hover:text-ink"}`}
                        >
                          {column.label}
                          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className={`h-3 w-3 ${active ? "opacity-100" : "opacity-25"}`}>
                            <path d={active && sort?.dir === "asc" ? "m5 12 5-5 5 5" : "m5 8 5 5 5-5"} />
                          </svg>
                        </button>
                      ) : column.label}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {pageOrders.map((order) => (
                <tr key={order.id} className={`border-t border-edge transition-colors ${
                  order.side === "buy"
                    ? "bg-[#fdf3f3] hover:bg-[#fbeaea] dark:bg-[#2b1717]/70 dark:hover:bg-[#3a1c1c]/80"
                    : order.side === "sell"
                      ? "bg-[#effaf5] hover:bg-[#e2f6ec] dark:bg-[#10291f]/70 dark:hover:bg-[#143728]/80"
                      : ""
                }`}>
                  {visibleColumns.map((item) => {
                    const column = ORDER_COLUMNS.find((c) => c.key === item.key)!;
                    return (
                      <td key={item.key} style={{ width: column.minWidth }} className={`overflow-hidden px-3 py-2.5 ${column.align === "right" ? "text-right" : column.align === "center" ? "text-center" : "text-left"}`}>
                        {renderCell(order, item.key)}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {totalPages > 1 && (readOnly ? (
          <div className="border-t border-edge px-3 pb-2">
            <p aria-live="polite" className="pt-2 text-center text-xs text-muted">共 {searchedOrders.length} 笔</p>
            <Pagination label="订单分页" page={safePage + 1} total={totalPages} onChange={target => changePage(target - 1)} />
          </div>
        ) : (
          <nav aria-label="订单分页" className="flex flex-wrap items-center justify-between gap-2 border-t border-edge px-5 py-2.5">
            <span aria-live="polite" className="text-[11px] text-faint">
              第 {safePage + 1} / {totalPages} 页 · 共 {searchedOrders.length} 笔
            </span>
            <div className="flex items-center gap-1">
              <IconButton size="sm" framed
                type="button"
                disabled={safePage === 0}
                onClick={() => changePage(safePage - 1)}
                title="上一页"
                label="上一页"
                className=""
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5"><path d="m15 18-6-6 6-6" /></svg>
              </IconButton>
              {Array.from({ length: Math.min(totalPages, 7) }, (_, index) => {
                // 页码窗口：当前页居中，超出 7 页时取窗口
                const start = Math.max(0, Math.min(safePage - 3, totalPages - 7));
                const pageNo = start + index;
                if (pageNo >= totalPages) return null;
                return (
                  <button
                    key={pageNo}
                    type="button"
                    onClick={() => changePage(pageNo)}
                    aria-label={`第 ${pageNo + 1} 页`}
                    aria-current={pageNo === safePage ? "page" : undefined}
                    className={`inline-flex h-7 min-w-7 items-center justify-center rounded-[8px] px-1.5 text-xs transition-colors ${
                      pageNo === safePage
                        ? "bg-ink font-semibold text-white dark:bg-white dark:text-black"
                        : "border border-edge text-muted hover:bg-bg-gray hover:text-ink dark:border-white/10 dark:hover:bg-white/10"
                    }`}
                  >
                    {pageNo + 1}
                  </button>
                );
              })}
              <IconButton size="sm" framed
                type="button"
                disabled={safePage >= totalPages - 1}
                onClick={() => changePage(safePage + 1)}
                title="下一页"
                label="下一页"
                className=""
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="h-3.5 w-3.5"><path d="m9 18 6-6-6-6" /></svg>
              </IconButton>
            </div>
          </nav>
        ))}
        </>
      )}

      {columnManagerOpen && typeof document !== "undefined" && createPortal(
        <div className="fixed inset-0 z-[9999] flex items-start justify-center p-6 pt-[12vh]">
          <div className="absolute inset-0 bg-black/40" onClick={() => setColumnManagerOpen(false)} />
          <div className="relative w-full max-w-[320px] overflow-clip rounded-[16px] border border-edge bg-white shadow-pop dark:bg-[#1c1c1e]">
            <div className="flex items-center justify-between gap-2 border-b border-edge px-4 py-3">
              <h3 className="text-base font-semibold text-ink">需要显示哪些列</h3>
              <button
                type="button"
                onClick={() => setColumnManagerOpen(false)}
                aria-label="关闭"
                className="inline-flex h-7 w-7 flex-none items-center justify-center rounded-full text-ink-2 transition-colors hover:bg-black/5 dark:hover:bg-white/10"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" className="h-3.5 w-3.5">
                  <path d="M18 6 6 18" /><path d="m6 6 12 12" />
                </svg>
              </button>
            </div>
            <div className="max-h-[55vh] overflow-y-auto py-1.5">
              <div className="mx-2 flex items-center rounded-[8px] px-2 py-1.5 transition-colors hover:bg-bg-gray">
                <FlatCheckbox checked={manageColumns.every((item) => item.visible)} onChange={toggleAllColumns} label="全部" />
              </div>
              {manageColumns.map((item, index) => (
                <div key={item.key} onDragOver={(event) => event.preventDefault()} onDrop={() => dropColumn(index)} className="mx-2 flex items-center gap-1.5 rounded-[8px] px-2 py-1.5 transition-colors hover:bg-bg-gray">
                  <FlatCheckbox checked={item.visible} onChange={() => toggleColumn(index)} label={ORDER_COLUMNS.find((column) => column.key === item.key)?.label ?? item.key} dim={!item.visible} />
                  <IconButton size="sm"
                    type="button"
                    draggable
                    onDragStart={(event) => { dragIndex.current = index; event.dataTransfer.effectAllowed = "move"; }}
                    onDragEnd={() => { dragIndex.current = null; }}
                    className=""
                    label={`拖动 ${ORDER_COLUMNS.find((column) => column.key === item.key)?.label ?? item.key} 排序`}
                    title="拖动排序"
                  >
                    <svg viewBox="0 0 24 24" fill="currentColor" className="h-4 w-4"><circle cx="8" cy="6" r="1.4" /><circle cx="16" cy="6" r="1.4" /><circle cx="8" cy="12" r="1.4" /><circle cx="16" cy="12" r="1.4" /><circle cx="8" cy="18" r="1.4" /><circle cx="16" cy="18" r="1.4" /></svg>
                  </IconButton>
                </div>
              ))}
            </div>
          </div>
        </div>
        ,
        document.body
      )}

      {tab === "today" && <div className={styles.orderHistoryShortcut}>
        <Capsule size="sm" variant="secondary" onClick={() => setTab("history")}>全部订单</Capsule>
      </div>}

      {exportOpen && (
        <AppModal title="导出订单" desc="Excel · .xlsx" size="lg" onClose={() => setExportOpen(false)} footer={
          <div className="flex flex-wrap justify-end gap-2">
            <Capsule variant="ghost" size="sm" type="button" onClick={() => setExportOpen(false)} className="">取消</Capsule>
            <Capsule variant="secondary" size="sm" type="button" disabled={exporting} onClick={() => void downloadExport()} className="disabled:opacity-60">{exporting ? "导出中…" : "导出"}</Capsule>
          </div>
        }>
          <div className="space-y-3">
            <div className="rounded-[12px] bg-bg-gray/70 px-4 py-3 text-xs dark:bg-white/5">
              <p className="font-semibold text-ink">当前筛选</p>
              <p className="mt-1.5 text-muted">
                时间：<span className="text-ink">{timeFilter.mode === "all" ? (tab === "today" ? "当日" : "历史") : timeDisplay(timeFilter).replace("委托时间:", "")}</span>
                <span className="mx-2 text-faint">·</span>
                市场：<span className="text-ink">{marketFilter === "ALL" ? "全部" : marketMeta(marketFilter).label}</span>
                <span className="mx-2 text-faint">·</span>
                类型：<span className="text-ink">{typeFilter === "all" ? "全部" : typeFilter === "stock" ? "股票" : "ETF"}</span>
                <span className="mx-2 text-faint">·</span>
                状态：<span className="text-ink">{statusFilter === "all" ? "全部" : STATUS_LABEL[statusFilter] ?? "其他"}</span>
              </p>
            </div>
            <MobileExplanation className="text-xs leading-relaxed text-muted" summary="导出当前筛选范围"><p>订单表包含成交数量、成交均价、原币金额、实付费用及已有的结算记录。缺少依据的单元格留空。</p></MobileExplanation>
            <label className="flex cursor-pointer items-start gap-2.5 rounded-[12px] bg-bg-gray/70 px-4 py-3 dark:bg-white/5">
              <span className={`mt-px flex h-[15px] w-[15px] flex-none items-center justify-center rounded-[3px] border transition-colors ${
                exportDetail ? "border-transparent bg-ink text-white dark:bg-white dark:text-black" : "border-edge-strong bg-transparent text-transparent"
              }`}>
                <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" className="h-3 w-3">
                  <path d="m2.4 6.4 2.5 2.5 4.7-5.8" />
                </svg>
              </span>
              <input type="checkbox" checked={exportDetail} onChange={(event) => setExportDetail(event.target.checked)} className="sr-only" />
              <span>
                <span className="text-xs font-semibold text-ink">包含订单明细</span>
                <span className="mt-0.5 block text-xs leading-relaxed text-muted">另附「订单明细」表：费用、已实现盈亏、成交后持仓和备注等。</span>
              </span>
            </label>
          </div>
          <div className="mt-4 border-t border-edge pt-4">
            <div className="mb-2 flex items-baseline justify-between">
              <h4 className="text-xs font-bold text-ink">最近导出</h4>
              {recentExports.length > 0 && <span className="text-[11px] text-faint">最近 20 条</span>}
            </div>
            {recentExports.length === 0 ? (
              <div className="rounded-[12px] bg-bg-gray/60 py-8 text-center text-xs text-faint dark:bg-white/5">暂无导出记录</div>
            ) : (
              <div className="overflow-x-auto rounded-[12px] border border-edge">
                <table className="w-full min-w-[620px] whitespace-nowrap text-[11px]">
                  <thead>
                    <tr className="bg-bg-gray text-muted dark:bg-white/5">
                      <th className="px-3 py-2 text-left font-semibold">订单导出时间范围</th>
                      <th className="px-3 py-2 text-left font-semibold">状态</th>
                      <th className="px-3 py-2 text-left font-semibold">文件名称</th>
                      <th className="px-3 py-2 text-left font-semibold">导出时间</th>
                      <th className="px-3 py-2 text-right font-semibold">文件大小</th>
                      <th className="px-3 py-2 text-center font-semibold">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recentExports.map((record) => (
                      <tr key={record.id} className="border-t border-edge">
                        <td className="px-3 py-2 text-muted">{record.range}</td>
                        <td className="px-3 py-2"><span className="inline-flex items-center gap-1 text-down"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className="h-2.5 w-2.5"><path d="m2.5 6.4 2.4 2.4 4.7-5.4" /></svg>{record.status}</span></td>
                        <td className="max-w-[160px] truncate px-3 py-2 text-ink" title={record.fileName}>{record.fileName}</td>
                        <td className="px-3 py-2 tabular-nums text-muted">{record.time}</td>
                        <td className="px-3 py-2 text-right tabular-nums text-muted">{record.size}</td>
                        <td className="px-3 py-2 text-center"><button type="button" disabled={exporting} onClick={() => void downloadExport(record)} className="text-[11px] font-semibold text-muted transition-colors hover:text-ink">重新导出</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </AppModal>
      )}

      {importOpen && (
        <AppModal title="导入订单" desc="券商历史订单 · .xlsx" size="lg" closeDisabled={importing} onClose={() => setImportOpen(false)} footer={
          <div className="flex flex-wrap justify-end gap-2">
            <Capsule variant="ghost" size="sm" type="button" disabled={importing} onClick={() => setImportOpen(false)}>关闭</Capsule>
            {importPreview && importPreview.dryRun && (
              <Capsule variant="secondary" size="sm"
                type="button"
                disabled={importing}
                onClick={() => fileInputRef.current?.click()}
                className="disabled:opacity-60"
              >
                选择其他文件
              </Capsule>
            )}
            {importPreview && importPreview.dryRun && (
              <Capsule variant="secondary" size="sm"
                type="button"
                disabled={importing || readyCount === 0 || !importBinding.current}
                onClick={() => void confirmImport()}
                className="disabled:opacity-60"
              >
                {importing ? "导入中…" : `确认导入 ${readyCount} 笔`}
              </Capsule>
            )}
          </div>
        }>
          <div className="space-y-3">
            <input ref={fileInputRef} type="file" accept=".xlsx" className="hidden" onChange={(event) => void onPickImportFile(event)} />
            {!importPreview && !importing && (
              <>
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  className="flex w-full flex-col items-center justify-center gap-2 rounded-[14px] border border-dashed border-edge-strong bg-bg-gray/50 px-6 py-10 text-center transition-colors hover:bg-bg-gray dark:bg-white/5 dark:hover:bg-white/10"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" className="h-8 w-8 text-muted">
                    <path d="M12 15V3m0 0 4 4m-4-4-4 4" />
                    <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
                  </svg>
                  <span className="text-sm font-semibold text-ink">选择 .xlsx 文件</span>
                  <span className="max-w-[420px] text-[11px] leading-relaxed text-muted">
                    选择包含实际成交、费用和明确时区的原始订单表，预览后确认导入。
                  </span>
                </button>
                <a href="/docs/broker-orders-format.md" target="_blank" rel="noreferrer" className="block text-center text-[11px] text-muted hover:text-ink">查看导入格式规范</a>
              </>
            )}
            {importing && (
              <div className="flex flex-col items-center justify-center gap-3 rounded-[14px] bg-bg-gray/50 py-10 dark:bg-white/5">
                <svg viewBox="0 0 24 24" fill="none" className="h-6 w-6 animate-spin text-brand"><circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="3" opacity="0.2" /><path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" /></svg>
                <span role="status" className="text-xs text-muted">{importPhase === "preview" ? "正在解析文件…" : importPhase === "submit" ? "正在导入订单…" : "正在核对导入回执…"}</span>
              </div>
            )}
            {importError && (
              <div role="alert" className="rounded-[12px] border border-down/30 bg-down/10 px-4 py-3 text-xs leading-relaxed text-down">{importError}</div>
            )}
            {importPreview && (
              <>
                <div className="rounded-[12px] bg-bg-gray/70 px-4 py-3 text-xs dark:bg-white/5">
                  <p className="font-semibold text-ink">{importPreview.fileName}</p>
                  <p role="status" className="mt-1.5 text-muted">
                    共识别 <span className="text-ink">{importPreview.totalFilled}</span> 笔已成交 · {importPreview.dryRun ? "可导入" : "已导入"} <span className="font-semibold text-ink">{importPreview.dryRun ? readyCount : importPreview.imported}</span> 笔 · 跳过 <span className="text-ink">{importPreview.skipped}</span> 笔 · 重复 <span className="text-ink">{importPreview.duplicated}</span> 笔
                  </p>
                </div>
                {importPreview.dryRun && <ul className="max-h-64 space-y-1 overflow-y-auto text-xs text-muted" aria-label="订单逐行预览">
                  {importPreview.rows.map(row => <li key={row.rowIndex}>第 {row.rowIndex} 笔 · {row.market} {row.code} · {row.state === "ready" ? `可导入 · 数量 ${row.quantity} · 费用 ${row.fees} ${row.currency}` : row.state === "ignored" ? "非已成交订单" : row.state === "duplicate" ? "重复成交" : row.reason || "待核对"}</li>)}
                </ul>}
                {importPreview.groups.length > 0 && (
                  <div className="overflow-x-auto rounded-[12px] border border-edge">
                    <table className="w-full min-w-[520px] whitespace-nowrap text-[11px]">
                      <thead>
                        <tr className="bg-bg-gray text-muted dark:bg-white/5">
                          <th className="px-3 py-2 text-left font-semibold">市场</th>
                          <th className="px-3 py-2 text-left font-semibold">代码</th>
                          <th className="px-3 py-2 text-right font-semibold">订单数</th>
                          <th className="px-3 py-2 text-left font-semibold">结果</th>
                        </tr>
                      </thead>
                      <tbody>
                        {importPreview.groups.map((group) => (
                          <tr key={group.recordId} className="border-t border-edge">
                            <td className="px-3 py-2 text-ink">
                              <span className="mr-1.5 inline-flex flex-none items-center justify-center rounded-[4px] px-1.5 py-px text-[10px] font-semibold text-white" style={{ backgroundColor: marketMeta(group.market).code === "USD" ? "#3b82f6" : marketMeta(group.market).code === "HKD" ? "#8b5cf6" : "#e0919f" }}>{group.market}</span>
                            </td>
                            <td className="px-3 py-2 font-mono text-muted">{group.code}</td>
                            <td className="px-3 py-2 text-right tabular-nums text-muted">{group.orderCount}</td>
                            <td className="px-3 py-2">
                              {group.action === "imported" ? (
                                <span className="inline-flex items-center gap-1 text-up">
                                  <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className="h-2.5 w-2.5"><path d="m2.5 6.4 2.4 2.4 4.7-5.4" /></svg>
                                  已导入
                                </span>
                              ) : (
                                <span className="text-faint">{group.reason || "跳过"}</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
        </AppModal>
      )}

      {detailOrder && (() => {
        const detail = detailOrder;
        const currency = detail.currency || currencyCode(detail.market);
        const icon = stockIcons[`${detail.market.toUpperCase()}:${detail.code.toUpperCase()}`];
        const money = (value: number | null | undefined, unit = currency) => value == null || !Number.isFinite(value) ? "—" : `${unit} ${fmtNum(value)}`;
        const unitPrice = (value: number | null | undefined) => value == null || !Number.isFinite(value)
          ? "—" : `${currency} ${fmtTradePrice(value)}`;
        const filled = detail.status === "filled";
        const actualFee = detail.actualFeeKnown !== false && filled
          && (detail.actualFeeKnown === true || detail.feeSource === "owner_recorded" || detail.feeSource === "broker_reported");
        const settlementCurrency = detail.settlementCurrency || currency;
        const side = orderSideLabel(detail);
        const rows: [string, React.ReactNode][] = [
          ["交易账户", detail.broker || "—"], ["订单编号", detail.orderNo ? <span key="number" className="inline-flex items-center gap-1">
            {detail.orderNo}<button type="button" className="text-[10px] underline" onClick={() => void copyOrderNo(detail)}>{copiedId === detail.id ? "已复制" : "复制"}</button>
          </span> : "—"],
          ...(detail.relatedOrderNos?.length ? [["原件订单编号", detail.relatedOrderNos.join(" · ")] as [string, string]] : []),
          ["创建时间", detail.createdAt ? formatOrderTime(detail.createdAt, detail.market) : "—"],
          ["成交时间", filled && detail.tradedAt ? executionTimeLabel(detail) : "—"],
          ...(detail.reviewedExecution?.cashDate ? [["中签扣款日期", detail.reviewedExecution.cashDate] as [string, string]] : []),
          ["订单类型", detail.side === "dividend" ? "股息入账" : ORDER_TYPE_LABEL[detail.orderType] ?? "—"],
          ["方向", <span key="side" className={detail.side === "buy" ? styles.orderBuy : detail.side === "sell" ? styles.orderSell : undefined}>{side}</span>],
          ["委托价格", unitPrice(detail.orderPrice === undefined ? (detail.orderType ? detail.price : null) : detail.orderPrice)],
          ["成交价格", unitPrice(detail.executedPrice === undefined ? (filled ? detail.price : null) : detail.executedPrice)],
          ["成交金额", money(filled ? detail.amount : null)],
          ["成交数量", fmtQty(detail.filledQty ?? (filled ? detail.qty : ""))],
          ["已实现盈亏", detail.realizedPnl == null ? "待核对" : money(detail.realizedPnl, detail.realizedPnlCurrency || currency)],
          ["结算币种", settlementCurrency],
          ["实际结算净额", filled && detail.settlementAmount != null ? money(detail.settlementAmount, settlementCurrency) : "—"],
          ["订单状态", orderStatusLabel(detail)],
          ...(detail.tif ? [["有效期", VALIDITY_LABEL[detail.tif] ?? detail.tif] as [string, string]] : []),
          ...(!readOnly ? [["委托数量", fmtQty(detail.qty)] as [string, string]] : []),
          ...(detail.triggerPrice != null ? [["触发价", unitPrice(detail.triggerPrice)] as [string, string]] : []),
          ...(detail.triggerStatus ? [["触发状态", detail.triggerStatus] as [string, string]] : []),
          ...(!readOnly && detail.positionQtyAfter != null ? [["成交后持仓", fmtQty(detail.positionQtyAfter)
            + (detail.positionCostAfter == null ? "" : ` @ ${unitPrice(detail.positionCostAfter)}`)] as [string, string]] : []),
          ...(detail.session ? [["时段", detail.session] as [string, string]] : []),
          ...(detail.note ? [["备注", detail.note] as [string, string]] : []),
        ];
        return <AppModal title={detail.reviewedExecution ? "账单成交详情" : "订单详情"} size="md" className={styles.orderModal} onClose={() => setDetailOrder(null)}>
          <section className={styles.orderDetail}>
            <div className={styles.orderDetailIdentity}>
              <SafeAssetImage src={icon} className="h-8 w-8 shrink-0 rounded-full object-cover"
                fallback={<MarketIcon market={detail.market} size={28} />} />
              <span className="min-w-0"><strong className={styles.orderDetailName}>{detail.name}</strong><small>{detail.market} {detail.code}</small></span>
            </div>
            <h4>交易信息</h4>
            <dl className={`${styles.orderDetailCard} ${styles.orderDetailValues}`}>{rows.map(([label, value]) =>
              <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
            {!detail.reviewedExecution && <div className={styles.orderDetailHistory}><OrderHistory order={detail} /></div>}
            <div className={styles.orderDetailFees}>
              <h4>费用明细</h4>
              <dl className={styles.orderDetailValues}><div><dt>合计费用</dt><dd>{actualFee ? money(detail.fees, detail.feeCurrency || currency) : "待核对"}</dd></div></dl>
            </div>
            {!readOnly && !detail.apiManaged && !detail.historyLocked && (onEdit || onDelete || detail.status === "pending") && <div className="mt-4 flex flex-wrap justify-end gap-2">
              {detail.status === "pending" && <Capsule size="sm" variant="secondary" onClick={() => void handleCancel(detail)}>撤单</Capsule>}
              {onEdit && <Capsule size="sm" variant="secondary" onClick={() => { setDetailOrder(null); onEdit(detail); }}>编辑</Capsule>}
              {onDelete && <Capsule size="sm" variant="ghost" disabled={deletingId === detail.id} onClick={() => onDelete(detail)}>删除</Capsule>}
            </div>}
          </section>
        </AppModal>;
      })()}
    </Wrapper>
  );
}
