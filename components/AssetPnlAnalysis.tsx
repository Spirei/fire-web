"use client";
import { IconButton, Capsule } from "@/components/Capsule";

import { usePnlCalendarState } from "@/lib/usePnlCalendarState";

import { useRates } from "@/lib/useRates";
import { holdingAccountMarket } from "@/lib/stockAccount";
import { accountHoldingPrice, convertAccountAmount } from "@/lib/accountCash";
import { platformRequest, PlatformRequestError } from "@/lib/platformRequest";
import { readQuoteBatches, applyQuoteBatches } from "@/lib/quoteBatches";
import { accountReadHeaders, privateReadEpoch, recordsReadSignature } from "@/lib/privateReadContext";
import { usePrivateReadRevision } from "@/lib/usePrivateReadRevision";
import { useWorkspaceForeground } from "@/lib/useWorkspaceForeground";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { type Quote, type StockRecord, type TradeOrder } from "@/lib/types";
import { MARKET_CURRENCY } from "@/lib/currency";
import PnlTrendChart, { type PnlTrendPoint } from "@/components/PnlTrendChart";
import PnlCalendar from "@/components/PnlCalendar";
import MarketIcon from "@/components/MarketIcon";
import CurrencyFlag from "@/components/CurrencyFlag";
import { ensureStockIcon, useAssetIcons } from "@/lib/useAssetIcons";
import { getMarketBadge } from "@/lib/marketBadge";
import { useMarketBadge, useMarketBadgeVisible } from "@/lib/useMarketBadge";
import { usePersistedState } from "@/lib/usePersistedState";
import { showToast } from "@/lib/toast";
import { buildPortfolioLedger } from "@/lib/portfolioLedger";
import { CURRENCIES, CURRENCY_SYMBOLS, useDisplayCurrency } from "@/lib/currencyPrefs";
import { fmtMoney, fmtMoneyCalendarCell, fmtMoneyCalendarCompact, fmtMoneyCompact, localDateKey } from "@/lib/format";
import { registeredPnlCalendar, buildDailyAssetSeries, buildDayDetailRows, buildMonthCells, buildYearSummary, savePnlCalendarPref, type CalendarDayRow } from "@/lib/pnlCalendar";
import { fetchBenchmarkKline, fetchPortfolioBundle, normalizeCloses, peekPortfolioBundle } from "@/lib/portfolioSeries";
import EtfDoubleBadge from "@/components/EtfDoubleBadge";
import { useMobileHorizontalSwipe } from "@/lib/useMobileHorizontalSwipe";


type PnlRow = {
  accountMarket?: string;
  id: string;
  name: string;
  code: string;
  market: "US" | "HK" | "CN" | "JP" | "KR";
  pnl: number;
  rate: number;
  price: number;
  cost: number;
  qty: number;
  realizedPnl?: number;
  unrealizedPnl?: number;
  investedCapital?: number;
  complete?: boolean;
};


interface CloseItem {
  d: string;
  c: number;
}

const SUPPORTED = new Set(["US", "HK", "CN", "JP", "KR"]);

// 基准对比（收益率趋势图）：主要市场指数（日 K 数据源：US/HK 用指数 ETF，CN 用指数代码）
const BENCHMARKS: { key: string; label: string; market: string; code: string; index?: boolean }[] = [
  { key: "spy", label: "标普 500", market: "US", code: "SPY" },
  { key: "qqq", label: "纳斯达克", market: "US", code: "QQQ" },
  { key: "dia", label: "道琼斯", market: "US", code: "DIA" },
  { key: "hsi", label: "恒生指数", market: "HK", code: "02800", index: true },
  { key: "sse", label: "上证指数", market: "CN", code: "sh000001", index: true },
  { key: "szse", label: "深证成指", market: "CN", code: "sz399001", index: true }
] as const;

const WEIGHT_OPTIONS = [
  ["simple", "简单加权"],
  ["time", "时间加权"]
] as const;


// 分享截图：html2canvas 懒加载 + dataURL → Blob（与资产分析-账户资产分享卡同款）
let html2canvasPromise: Promise<typeof import("html2canvas")> | null = null;
function loadHtml2canvas() {
  if (!html2canvasPromise) html2canvasPromise = import("html2canvas");
  return html2canvasPromise;
}

function dataUrlToBlob(dataUrl: string) {
  const comma = dataUrl.indexOf(",");
  const mime = /^data:([^;]+)/.exec(dataUrl.slice(0, comma))?.[1] || "image/png";
  const binary = atob(dataUrl.slice(comma + 1));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return new Blob([bytes], { type: mime });
}

function BackIcon() {
  return <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="2"><path d="m15 18-6-6 6-6" /></svg>;
}

function FilterIcon() {
  return <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8"><path d="M4 5h16l-6 7v5l-4 2v-7L4 5Z" /></svg>;
}

function MarketBadge({ market, code }: { market: PnlRow["market"]; code: string }) {
  const visible = useMarketBadgeVisible();
  const b = useMarketBadge(market, code);
  if (!visible) return null;
  return (
    <span className="inline-flex h-[18px] w-[30px] flex-none items-center justify-center rounded-[4px] text-[10px] font-bold leading-none" style={{ background: b.bg, color: b.fg }}>
      {b.label}
    </span>
  );
}

function ClosedBadge() {
  return <small className="flex-none whitespace-nowrap rounded-full bg-bg-gray px-1.5 py-0.5 text-[9px] font-semibold text-muted">已清仓</small>;
}

function PnlStockIcon({ src, name, market, code }: { src?: string; name: string; market: string; code: string }) {
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  const retryKey = useRef(0);

  useEffect(() => { setAttempt(0); setFailed(false); }, [src]);

  const retryable = Boolean(src && !/^(data|blob):/i.test(src));
  const source = src && attempt > 0 && retryable ? `${src}${src.includes("?") ? "&" : "?"}_alcor_retry=${retryKey.current}` : src;
  return <span className="relative flex-none">
    {!source || failed ? <span className="grid h-8 w-8 place-items-center rounded-full bg-bg-gray text-xs font-bold text-muted">{name.slice(0, 1) || "?"}</span> : <img
      src={source}
      alt=""
      onError={() => {
        if (attempt === 0) {
          retryKey.current = Date.now();
          setAttempt(1);
          void ensureStockIcon(market.toUpperCase(), code.toUpperCase(), true);
        } else setFailed(true);
      }}
      className="h-8 w-8 rounded-full object-cover"
    />}
    <EtfDoubleBadge market={market} code={code} name={name} />
  </span>;
}

/** 盈亏榜股票信息：状态统一放在代码行，避免名称长度造成布局跳动。 */
function AdaptivePnlIdentity({ row }: { row: PnlRow }) {
  const closed = row.qty <= 0;

  return (
    <div className="w-full min-w-0">
      <p className="truncate text-xs font-semibold" title={row.name}>{row.name}</p>
      <p className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[11px] text-muted">
        <MarketBadge market={row.market} code={row.code} />
        <span className="truncate">{row.code}</span>
        {closed && <ClosedBadge />}
      </p>
    </div>
  );
}


export default function AssetPnlAnalysis({
  onBack,
  ownerId = "",
  initialRecords,
  initialQuotes
}: {
  onBack?: () => void;
  ownerId?: string;
  initialRecords?: StockRecord[];
  initialQuotes?: Record<string, Quote>;
}) {
  const { stockIcons } = useAssetIcons(["stock"]);
  // 从资产分析页进入时固定复用点击当刻的数据，避免父层行情定时刷新触发整页历史重载。
  const initialRecordsRef = useRef(initialRecords);
  const initialQuotesRef = useRef(initialQuotes);
  initialRecordsRef.current = initialRecords;
  initialQuotesRef.current = initialQuotes;
  const signature = recordsReadSignature(initialRecords ?? []);
  const foreground = useWorkspaceForeground();
  const readRevision = usePrivateReadRevision();
  const initialEpoch = useRef(privateReadEpoch());
  const initialBundleRef = useRef(peekPortfolioBundle(330,{ownerId,signature}));
  const warmBundle = initialBundleRef.current;
  const [allRecords, setAllRecords] = useState<StockRecord[]>(() => initialRecords || []);
  const [records, setRecords] = useState<StockRecord[]>(() => (initialRecords || []).filter((record) => Number(record.qty) > 0));
  const [quotes, setQuotes] = useState<Record<string, Quote>>(() => initialQuotes || {});
  const rates = useRates();
  const [historyReady, setHistoryReady] = useState(Boolean(warmBundle));
  const [closesMap, setClosesMap] = useState<Record<string, CloseItem[]>>(() =>
    Object.fromEntries(
      (initialRecords || [])
        .map((record) => [record.id, normalizeCloses(warmBundle?.closes?.[record.id])] as const)
        .filter((entry) => entry[1].length > 0)
    )
  );
  const [benchmark, setBenchmark] = useState<{ key: string; closes: CloseItem[] } | null>(null);
  const [loading, setLoading] = useState(initialRecords === undefined);
  const [klineLoading, setKlineLoading] = useState(!warmBundle);
  const [loadError, setLoadError] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const lastReloadKey=useRef(0);

  const [period, setPeriod] = useState("全部");
  const [market, setMarket] = useState("全部");
  const { market: calMarket, setMarket: setCalMarket, month: calMonth, setMonth: setCalMonth, view: calView, setView: setCalView, mode: calendarMode, setMode: setCalendarMode } = usePnlCalendarState();
  const [chartTab, setChartTab] = useState<"return" | "asset">("return");
  const [rankMode, setRankMode] = useState<"profit" | "loss">("profit");
  const [detailMode, setDetailMode] = useState<"profit" | "loss">("profit");
  const rankSwipe = useMobileHorizontalSwipe((direction) => setRankMode(direction === "left" ? "loss" : "profit"));
  const detailSwipe = useMobileHorizontalSwipe((direction) => setDetailMode(direction === "left" ? "loss" : "profit"));
  // 盈亏总额卡片：货币（与资产分析页共用 key）、基准（多市场）、加权
  const { currency: displayCurrency, setCurrency: setDisplayCurrency } = useDisplayCurrency();
  // 基准 / 加权方式：走 usePersistedState（自动镜像到 cookie），刷新首帧就是用户选的那个，不会先闪默认
  const [benchKey, setBenchKey] = usePersistedState<string>("fire:asset-pnl-bench", "spy");
  const benchmarkReadKey = JSON.stringify([ownerId, benchKey, readRevision]);
  const benchCloses = useMemo(() => benchmark?.key === benchmarkReadKey ? benchmark.closes : [], [benchmark, benchmarkReadKey]);
  const [weighting, setWeighting] = usePersistedState<"simple" | "time">("fire:asset-pnl-weighting", "simple");
  const [currencyMenuOpen, setCurrencyMenuOpen] = useState(false);
  const [benchOpen, setBenchOpen] = useState(false);
  const [weightOpen, setWeightOpen] = useState(false);
  const [marketMenuOpen, setMarketMenuOpen] = useState(false);

  // 分享截图：第一块卡片（盈亏总额卡片）截图为 PNG，预览后复制 / 保存
  const cardRef = useRef<HTMLElement | null>(null);
  const [shareOpen, setShareOpen] = useState(false);
  const [shareImage, setShareImage] = useState<string | null>(null);
  const [shareBusy, setShareBusy] = useState<"render" | "copy" | "save" | null>(null);
  // 订单（时间加权：按订单轨迹跟踪持仓数量 + 每日现金流）
  const [orders, setOrders] = useState<TradeOrder[]>(() => warmBundle?.orders || []);
  // 收益日历-每日股票盈亏明细（点击日历某天弹出）
  const [dayDetail, setDayDetail] = useState<{ date: string; rows: CalendarDayRow[] } | null>(null);
  useLayoutEffect(() => {
    // Old disk snapshots have no account/security binding; they are disposable views, not ledger originals.
    try { localStorage.removeItem("fire:asset-pnl-snapshot:v1"); } catch { /* optional storage */ }
    const warm = peekPortfolioBundle(330,{ownerId,signature});
    setAllRecords(initialRecordsRef.current ?? []);
    setRecords((initialRecordsRef.current ?? []).filter(record => Number(record.qty) > 0));
    setQuotes(privateReadEpoch() === initialEpoch.current ? initialQuotesRef.current ?? {} : {});
    setOrders(warm?.orders ?? []); setClosesMap(warm?.closes ?? {}); setBenchmark(null);
    setHistoryReady(Boolean(warm));
  }, [ownerId,signature,readRevision]);

  useEffect(() => {
    if (!foreground) return;
    const controller = new AbortController(), epoch = privateReadEpoch();
    const force=lastReloadKey.current!==reloadKey; lastReloadKey.current=reloadKey;
    const active = () => !controller.signal.aborted && epoch === privateReadEpoch();
    setLoading(initialRecordsRef.current === undefined); setKlineLoading(true); setLoadError("");
    void (async () => {
      try {
        const readRecords = async () => {
          const rows = initialRecordsRef.current ?? await platformRequest<StockRecord[]>("/api/records",{signal:controller.signal,headers:accountReadHeaders(ownerId)},10000);
          if (!Array.isArray(rows)) throw Error("持仓数据格式无效");
          if (!active()) return rows;
          const positions = rows.filter(record => Number(record.qty) > 0);
          setAllRecords(rows); setRecords(positions); setLoading(false);
          if (positions.length) {
            const result = await readQuoteBatches(positions,controller.signal,{ownerId});
            if (active()) setQuotes(previous => applyQuoteBatches(previous,result,positions,positions));
          } else setQuotes({});
          return rows;
        };
        const [rows,bundle] = await Promise.all([readRecords(),fetchPortfolioBundle({days:330,ownerId,signature,signal:controller.signal,force})]);
        if (!active()) return;
        setOrders(bundle?.orders ?? []); setHistoryReady(Boolean(bundle));
        setClosesMap(Object.fromEntries(rows.map(record => [record.id,normalizeCloses(bundle?.closes?.[record.id])])));
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof PlatformRequestError && [401,403].includes(error.status ?? 0)) {
          setAllRecords([]); setRecords([]); setQuotes({}); setOrders([]); setClosesMap({}); setBenchmark(null); setHistoryReady(false);
        }
        setLoadError(error instanceof Error ? error.message : "资产盈亏数据加载失败");
      } finally { if (!controller.signal.aborted) { setLoading(false); setKlineLoading(false); } }
    })();
    return () => controller.abort();
  }, [ownerId,signature,readRevision,foreground,reloadKey]);

  useEffect(() => {
    if (!foreground) return;
    const controller = new AbortController();
    const bench = BENCHMARKS.find(item => item.key === benchKey) || BENCHMARKS[0];
    void fetchBenchmarkKline(bench.market,bench.code,330,bench.index,{ownerId,signal:controller.signal}).then(items => {
      if (!controller.signal.aborted) setBenchmark({ key: benchmarkReadKey, closes: items });
    }).catch(() => { if (!controller.signal.aborted) setBenchmark(null); });
    return () => controller.abort();
  }, [ownerId,benchKey,benchmarkReadKey,foreground]);

  const toUsd = (marketKey: string, value: number) => {
    const iso = MARKET_CURRENCY[marketKey];
    return iso ? convertAccountAmount(value,iso,rates,"USD") : Number.NaN;
  };

  const positions = useMemo<PnlRow[]>(
    () =>
      records.map((r) => {
        const qty = Number(r.qty) || 0;
        const price = accountHoldingPrice(r,quotes);
        const cost = r.cost === "" || r.cost == null ? Number.NaN : Number(r.cost);
        const mv = toUsd(r.market, price * qty);
        const cv = toUsd(r.market, cost * qty);
        const pnl = mv - cv;
        return {
          id: r.id,
          name: r.name || r.code,
          code: r.code,
          market: r.market as PnlRow["market"],
          accountMarket: holdingAccountMarket(r),
          pnl,
          rate: Number.isFinite(cost) && cost !== 0 ? (price-cost)/Math.abs(cost)*100 : Number.NaN,
          price,
          cost,
          qty
        };
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [records, quotes, rates]
  );

  const lifetimePositions = useMemo<PnlRow[]>(() => {
    const ledger = buildPortfolioLedger(
      allRecords,
      orders,
      (record) => accountHoldingPrice(record,quotes), rates
    );
    return allRecords.flatMap((record) => {
      const item = ledger.get(record.id);
      if (!item) return [];
      const totalPnl = toUsd(record.market, item.totalPnl);
      const realizedPnl = toUsd(record.market, item.realizedPnl);
      const unrealizedPnl = toUsd(record.market, item.unrealizedPnl);
      const investedCapital = toUsd(record.market, item.investedCapital);
      const qty = Number(record.qty) || 0;
      if (qty <= 0 && Math.abs(totalPnl) < 0.005) return [];
      return [{
        id: record.id,
        name: record.name || record.code,
        code: record.code,
        market: record.market as PnlRow["market"],
        accountMarket: holdingAccountMarket(record),
        pnl: totalPnl,
        rate: investedCapital ? (totalPnl / investedCapital) * 100 : 0,
        price: accountHoldingPrice(record,quotes),
        cost: Number(record.cost) || 0,
        qty,
        realizedPnl,
        unrealizedPnl,
        investedCapital,
        complete: item.complete
      }];
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allRecords, orders, quotes, rates]);

  const byMarket = (rows: PnlRow[], key: string) =>
    rows.filter(
      (row) =>
        key === "全部" ||
        (key === "美股" && (row.accountMarket || row.market) === "US") ||
        (key === "港股" && (row.accountMarket || row.market) === "HK") ||
        (key === "A股" && (row.accountMarket || row.market) === "CN")
    );
  const positionsFiltered = useMemo(() => byMarket(positions, market), [positions, market]);
  const lifetimeFiltered = useMemo(() => byMarket(lifetimePositions, market), [lifetimePositions, market]);
  const calPositions = useMemo(() => byMarket(positions, calMarket), [positions, calMarket]);

  const totalPnl = useMemo(() => historyReady ? lifetimeFiltered.reduce((sum, p) => sum + p.pnl, 0) : Number.NaN, [lifetimeFiltered,historyReady]);
  const realizedPnlTotal = useMemo(() => historyReady ? lifetimeFiltered.reduce((sum, p) => sum + (p.realizedPnl ?? Number.NaN), 0) : Number.NaN, [lifetimeFiltered,historyReady]);
  const unrealizedPnlTotal = useMemo(() => lifetimeFiltered.reduce((sum, p) => sum + (p.unrealizedPnl ?? Number.NaN), 0), [lifetimeFiltered]);
  const costBasis = useMemo(() => lifetimeFiltered.reduce((sum, p) => sum + (p.investedCapital ?? Number.NaN), 0), [lifetimeFiltered]);
  const hasRegisteredHistory=orders.some(order=>order.executionModel==='source_registered_history');
  const returnPct = hasRegisteredHistory || !historyReady || !lifetimeFiltered.every(row => row.complete) || !Number.isFinite(totalPnl) || !(costBasis > 0) ? null : (totalPnl / costBasis) * 100;

  // 盈亏总额卡片：货币换算 + 基准（多市场）
  const currencyFactor = displayCurrency === "USD" ? 1 : rates[displayCurrency] > 0 ? rates[displayCurrency] : Number.NaN;
  const curSymbol = CURRENCY_SYMBOLS[displayCurrency] || displayCurrency;
  const curOption = CURRENCIES.find((o) => o.code === displayCurrency) || CURRENCIES[0];
  const moneyDisp = (value: number) => {
    const converted = value * currencyFactor;
    if (!Number.isFinite(converted)) return "—";
    const body = Math.abs(converted) >= 1e7 ? fmtMoneyCompact(Math.abs(converted), curSymbol) : fmtMoney(Math.abs(converted), curSymbol);
    return `${converted >= 0 ? "+" : "−"}${body}`;
  };
  const compactDisp = (value: number) => {
    const converted = value * currencyFactor;
    if (!Number.isFinite(converted)) return "—";
    const abs = Math.abs(converted);
    const sign = converted < 0 ? "−" : "+";
    return `${sign}${fmtMoneyCalendarCompact(abs, curSymbol)}`;
  };
  const calendarAmount = (value: number) => {
    const converted = value * currencyFactor;
    if (!Number.isFinite(converted)) return "—";
    return `${converted < 0 ? "−" : "+"}${fmtMoneyCalendarCompact(Math.abs(converted), curSymbol, 1e4)}`;
  };
  const narrowDisp = (value: number) => {
    const converted = value * currencyFactor;
    if (!Number.isFinite(converted)) return "—";
    return `${converted < 0 ? "−" : "+"}${fmtMoneyCalendarCell(Math.abs(converted), curSymbol)}`;
  };
  const benchLabel = BENCHMARKS.find((b) => b.key === benchKey)?.label ?? "标普 500";

  const winners = useMemo(() => [...lifetimeFiltered].filter((p) => p.pnl > 0).sort((a, b) => b.pnl - a.pnl), [lifetimeFiltered]);
  const losers = useMemo(() => [...lifetimeFiltered].filter((p) => p.pnl < 0).sort((a, b) => a.pnl - b.pnl), [lifetimeFiltered]);
  const ranking = rankMode === "profit" ? winners.slice(0, 5) : losers.slice(0, 5);
  const maxRank = Math.max(...ranking.map((row) => Math.abs(row.pnl)), 1);

  const rows = detailMode === "profit" ? winners : losers;

  // 每日组合 USD 资产 → 日盈亏 / 收益率 / 总资产趋势（按传入的持仓子集计算）
  // 同时按订单轨迹跟踪持仓数量与现金流，产出时间加权 timeIndex（与资产分析页口径一致）
  const buildDailyAsset = useCallback(
    (rows: PnlRow[]) => {
      // 口径已抽到 lib/pnlCalendar：与资产分析页共用同一份日资产序列算法
      return buildDailyAssetSeries({
        positions: rows.map((row) => ({ id: row.id, name: row.name, code: row.code, market: row.market, qty: row.qty })),
        closesMap,
        orders,
        rates
      });
    },
    [closesMap, rates, orders]
  );
  const dailyAsset = useMemo(() => buildDailyAsset(positionsFiltered), [buildDailyAsset, positionsFiltered]);
  const calDailyAsset = useMemo(() => buildDailyAsset(calPositions), [buildDailyAsset, calPositions]);

  // 周期筛选：按所选区间截取日资产序列
  const periodStart = useMemo(() => {
    const now = new Date();
    const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    switch (period) {
      case "本月": return iso(now).slice(0, 7) + "-01";
      case "近 1 月": { const d = new Date(now); d.setMonth(d.getMonth() - 1); return iso(d); }
      case "近 6 月": { const d = new Date(now); d.setMonth(d.getMonth() - 6); return iso(d); }
      case "本年": return `${now.getFullYear()}-01-01`;
      case "近 1 年": { const d = new Date(now); d.setFullYear(d.getFullYear() - 1); return iso(d); }
      default: return "";
    }
  }, [period]);

  const dailyAssetFiltered = useMemo(
    () => (periodStart ? dailyAsset.filter((p) => p.date >= periodStart) : dailyAsset),
    [dailyAsset, periodStart]
  );

  const chartPoints = useMemo<PnlTrendPoint[]>(() => {
    const benchMap = new Map(benchCloses.map((it) => [it.d, it.c]));
    // 基准首值回填：基准数据起始日晚于组合首日时，首个点若为 0，
    // PnlTrendChart 的 startBench 会回退成 1，把基准线算成几万%（如 600/1-1）。
    let lastBench = benchCloses.length > 0 ? Number(benchCloses[0].c) || 0 : 0;
    return dailyAssetFiltered.map(({ date, asset, timeIndex }) => {
      const next = benchMap.get(date);
      if (next !== undefined) lastBench = next;
      return { date, asset, benchmark: lastBench, timeIndex };
    });
  }, [dailyAssetFiltered, benchCloses]);

  // 跑赢幅度 = 我的组合区间收益率 − 基准区间收益率（与资产分析页口径一致；时间加权用 timeIndex）
  const myTrendReturn = useMemo(() => {
    if (chartPoints.length < 2) return Number.NaN;
    if (weighting === "time") {
      const first = chartPoints[0].timeIndex;
      const last = chartPoints[chartPoints.length - 1].timeIndex;
      return first > 0 ? (last / first - 1) * 100 : 0;
    }
    const first = chartPoints[0].asset;
    const last = chartPoints[chartPoints.length - 1].asset;
    return first > 0 ? (last / first - 1) * 100 : 0;
  }, [chartPoints, weighting]);
  const benchTrendReturn = useMemo(() => {
    const vals = chartPoints.filter((p) => p.benchmark > 0);
    if (vals.length < 2) return Number.NaN;
    return (vals[vals.length - 1].benchmark / vals[0].benchmark - 1) * 100;
  }, [chartPoints]);
  const benchDiff = myTrendReturn - benchTrendReturn;

  // 全部：累计账本盈亏；其余周期：期末实际资产 − 期初实际资产 − 区间净流入。
  // 使用筛选区间之前的最后一个交易日作基线，避免所有周期误用同一个累计总额。
  const periodMetrics = useMemo(() => {
    if(hasRegisteredHistory&&period!=="全部")return {pnl:null,rate:null};
    if (period === "全部") return { pnl: totalPnl, rate: returnPct };
    if (dailyAssetFiltered.length < 2) return {pnl:null,rate:null};
    const first = dailyAssetFiltered[0];
    const last = dailyAssetFiltered[dailyAssetFiltered.length - 1];
    const firstIndex = dailyAsset.findIndex((item) => item.date === first.date);
    const baseline = firstIndex > 0 ? dailyAsset[firstIndex - 1] : first;
    const pnl = last.actual - baseline.actual - (last.flow - baseline.flow);
    const rate = baseline.timeIndex > 0 ? (last.timeIndex / baseline.timeIndex - 1) * 100 : 0;
    return {
      pnl: Number.isFinite(pnl) ? pnl : null,
      rate: Number.isFinite(rate) ? rate : null
    };
  }, [period, dailyAsset, dailyAssetFiltered, totalPnl, returnPct,hasRegisteredHistory]);
  const periodPnl = periodMetrics.pnl;
  const periodRate = periodMetrics.rate;

  const registeredCalendar = useMemo(() => hasRegisteredHistory ? registeredPnlCalendar(orders, rates, calMonth.y, calMonth.m, calMarket) : null, [hasRegisteredHistory, orders, rates, calMonth, calMarket]);
  const calDays = useMemo(() => registeredCalendar?.days ?? buildMonthCells(calDailyAsset, calMonth.y, calMonth.m), [registeredCalendar, calMonth, calDailyAsset]);

  // 年视图：展示所选年份每个月的收益 / 收益率（收益=当月日盈亏合计，收益率=相对上月月末资产）
  const yearSummary = useMemo(
    () => registeredCalendar?.months ?? buildYearSummary(calDailyAsset, calMonth.y, calMonth.m),
    [registeredCalendar, calMonth, calDailyAsset]
  );

  // 收益日历某天 → 每只股票的当日盈亏（当日收盘 − 前一日收盘）× 数量，按日历市场筛选，USD
  const openDayDetail = (date: string) => {
    const rows = buildDayDetailRows({ date, positions: calPositions, closesMap, rates });
    if (rows.length === 0) return;
    setDayDetail({ date, rows });
  };

  const updatedAt = new Date().toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
  const dateRange = klineLoading
    ? ""
    : dailyAssetFiltered.length > 1
      ? `${dailyAssetFiltered[0].date.replace(/-/g, "/")} - ${dailyAssetFiltered[dailyAssetFiltered.length - 1].date.replace(/-/g, "/")}`
      : "暂无数据";


  // 分享截图：把第一块卡片（盈亏总额卡片）渲染成 PNG
  const renderShareCard = async () => {
    const card = cardRef.current;
    if (!card) throw new Error("卡片尚未准备好");
    if (document.fonts?.ready) await document.fonts.ready;
    await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    const { default: html2canvas } = await loadHtml2canvas();
    return html2canvas(card, {
      backgroundColor: null,
      width: card.offsetWidth,
      height: card.offsetHeight,
      scale: 3,
      useCORS: true,
      logging: false
    });
  };

  const openShare = async () => {
    if (shareBusy) return;
    setShareBusy("render");
    showToast("正在生成分享图…");
    try {
      const canvas = await renderShareCard();
      setShareImage(canvas.toDataURL("image/png"));
      setShareOpen(true);
    } catch (error) {
      showToast(error instanceof Error ? error.message : "生成失败", "err");
    } finally {
      setShareBusy(null);
    }
  };

  const copyShare = async () => {
    if (shareBusy || !shareImage) return;
    setShareBusy("copy");
    showToast("正在生成图片…");
    try {
      const blob = dataUrlToBlob(shareImage);
      if (window.isSecureContext && navigator.clipboard?.write) {
        try {
          await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
          showToast("已复制图片");
          return;
        } catch { /* 局域网环境使用服务端剪贴板兜底 */ }
      }
      const response = await fetch("/api/clipboard", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ image: shareImage }) });
      if (!response.ok) throw new Error("复制失败，请改用保存图片");
      showToast("已复制图片");
    } catch (error) {
      showToast(error instanceof Error ? error.message : "复制失败", "err");
    } finally {
      setShareBusy(null);
    }
  };

  const saveShare = async () => {
    if (shareBusy || !shareImage) return;
    setShareBusy("save");
    try {
      const link = document.createElement("a");
      link.href = shareImage;
      link.download = `盈亏总额-${localDateKey()}.png`;
      link.click();
      showToast("分享图已保存");
    } catch (error) {
      showToast(error instanceof Error ? error.message : "保存失败", "err");
    } finally {
      setShareBusy(null);
    }
  };

  return (
    <div className="w-full max-w-[760px]">
      {/* 页面标题行（取消大卡片模式：普通页面流式布局，与资产分析页一致） */}
      <div className="flex items-center gap-3">
        {onBack && (
          <IconButton size="md" framed type="button" onClick={onBack} label="返回资产分析" className=""><BackIcon /></IconButton>
        )}
        <div><h1 className="text-xl font-bold tracking-tight">资产盈亏分析</h1><p className="mt-0.5 text-xs text-muted">更新至 {updatedAt}</p></div>
      </div>

      <div className="mt-3 mb-4 flex items-center gap-3">
        <div className="flex min-w-0 items-center gap-3 overflow-x-auto pb-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {["本月", "近 1 月", "近 6 月", "本年", "近 1 年", "全部"].map((item) => (
            <button aria-pressed={period === item} key={item} onClick={() => setPeriod(item)} className={`flex-none rounded-full border px-3 py-1.5 text-xs font-semibold transition-colors ${period === item ? "border-[#3297f6] bg-[#3297f6]/15 text-[#3297f6] shadow-sm" : "border-edge text-muted hover:bg-bg-gray"}`}>{item}</button>
          ))}
        </div>
        {/* 市场筛选按钮：紧跟「全部」右侧（在滚动容器外，下拉不被裁剪） */}
        <div className="relative flex-none">
          <button
            type="button"
            onClick={() => setMarketMenuOpen((open) => !open)}
            title={`市场：${market}`}
            aria-label="选择市场"
            className={`grid h-8 w-8 flex-none place-items-center rounded-full border transition ${marketMenuOpen ? "border-edge-strong bg-bg-gray text-ink-2" : "border-edge text-muted hover:bg-bg-gray hover:text-ink-2"}`}
          >
            <FilterIcon />
          </button>
          {marketMenuOpen && (
            <>
              <div className="fixed inset-0 z-30" onClick={() => setMarketMenuOpen(false)} />
              <div className="absolute right-0 top-full z-40 mt-1 w-32 overflow-hidden rounded-xl border border-edge-strong bg-white p-1 shadow-pop">
                {(["全部", "美股", "港股", "A股"] as const).map((item) => (
                  <button
                    key={item}
                    type="button"
                    onClick={() => {
                      setMarket(item);
                      setMarketMenuOpen(false);
                    }}
                    className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-sm transition ${market === item ? "bg-bg-gray font-semibold text-ink" : "text-ink hover:bg-bg-gray"}`}
                  >
                    {item === "全部" ? (
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4">
                        <rect x="3.5" y="3.5" width="7" height="7" rx="1.8" />
                        <rect x="13.5" y="3.5" width="7" height="7" rx="1.8" />
                        <rect x="3.5" y="13.5" width="7" height="7" rx="1.8" />
                        <rect x="13.5" y="13.5" width="7" height="7" rx="1.8" />
                      </svg>
                    ) : (
                      <MarketIcon market={item === "美股" ? "US" : item === "港股" ? "HK" : "CN"} size={16} />
                    )}
                    {item}
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      </div>

        {loadError && records.length === 0 ? (
          <div className="card flex min-h-[260px] flex-col items-center justify-center gap-3 text-center">
            <p className="text-sm font-semibold text-ink-2">{loadError}</p>
            <p className="text-xs text-muted">请检查网络或登录状态后重试</p>
            <Capsule variant="secondary" size="sm" type="button" onClick={() => setReloadKey((key) => key + 1)} className="">重新加载</Capsule>
          </div>
        ) : loading ? (
          <div className="quiet-loading grid gap-5" role="status" aria-label="正在读取资产盈亏">
            <div className="h-[380px] animate-pulse rounded-card bg-bg-gray" />
            <div className="h-[380px] animate-pulse rounded-card bg-bg-gray" />
          </div>
        ) : (
          <>
            <section>
              <article ref={cardRef} className="card p-5">
                {/* 标题行：盈亏总额（货币下拉）+ 分享截图 */}
                <div className="flex items-center justify-between gap-3">
                  <div className="relative flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => setCurrencyMenuOpen((open) => !open)}
                      aria-expanded={currencyMenuOpen}
                      title="切换货币"
                      className="inline-flex items-center gap-1.5 text-sm font-semibold text-ink-2 transition-colors hover:text-ink"
                    >
                      <CurrencyFlag market={curOption.market} size={15} />
                      盈亏总额 ({displayCurrency})
                      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className={`h-3 w-3 transition-transform ${currencyMenuOpen ? "rotate-180" : ""}`}><path d="m5 7 5 5 5-5" /></svg>
                    </button>
                    {currencyMenuOpen && (
                      <>
                        <div className="fixed inset-0 z-30" onClick={() => setCurrencyMenuOpen(false)} />
                        <div className="absolute left-0 top-full z-40 mt-1 min-w-[150px] overflow-hidden rounded-xl border border-edge-strong bg-white p-1.5 shadow-pop">
                          {CURRENCIES.map((option) => (
                            <button
                              key={option.code}
                              type="button"
                              onClick={() => {
                                setDisplayCurrency(option.code);
                                setCurrencyMenuOpen(false);
                              }}
                              className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs transition ${displayCurrency === option.code ? "bg-[#3297f6]/15 font-bold text-[#3297f6]" : "text-ink hover:bg-bg-gray"}`}
                            >
                              <span className="flex items-center gap-2"><CurrencyFlag market={option.market} size={15} />{option.label}</span>
                              <small className="text-muted">{option.code}</small>
                            </button>
                          ))}
                        </div>
                      </>
                    )}
                  </div>
                  <IconButton size="md" framed
                    type="button"
                    onClick={() => void openShare()}
                    disabled={shareBusy !== null}
                    title={shareBusy === "render" ? "正在生成分享图…" : "分享截图"}
                    label="分享截图"
                    className="flex-none"
                  >
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4"><circle cx="18" cy="5" r="2.2" /><circle cx="6" cy="12" r="2.2" /><circle cx="18" cy="19" r="2.2" /><path d="m8 11 8-5M8 13l8 5" /></svg>
                  </IconButton>
                </div>

                {/* 盈亏总额大数字 / 收益率 / 日期（居中，对齐图1） */}
                <div className="mt-4 text-center">
                  {hasRegisteredHistory&&period==="全部"&&<p className="mb-2 text-xs text-muted">已登记盈亏</p>}
                  <p className={`text-3xl font-extrabold tracking-tight tabular-nums ${periodPnl==null||!Number.isFinite(periodPnl)?"text-muted":periodPnl >= 0 ? "text-up" : "text-down"}`}>{periodPnl==null||!Number.isFinite(periodPnl)?'—':moneyDisp(periodPnl)}</p>
                  <p className={`mt-2 text-lg font-bold ${periodRate==null||!Number.isFinite(periodRate)?"text-muted":periodRate >= 0 ? "text-up" : "text-down"}`}>{periodRate==null||!Number.isFinite(periodRate)?'—':`${periodRate>=0?'+':''}${periodRate.toFixed(2)}%`}</p>
                  <p className="mt-1.5 text-xs text-muted">{dateRange}</p>
                  {period === "全部" ? (
                    <p className="mt-2 text-[11px] text-muted">
                      已实现 <span className={realizedPnlTotal >= 0 ? "text-up" : "text-down"}>{moneyDisp(realizedPnlTotal)}</span>
                      <span className="mx-2 text-faint">·</span>
                      未实现 <span className={unrealizedPnlTotal >= 0 ? "text-up" : "text-down"}>{moneyDisp(unrealizedPnlTotal)}</span>
                    </p>
                  ) : periodPnl!=null ? (
                    <p className="mt-2 text-xs text-muted">已扣除买卖净流入</p>
                  ) : null}
                </div>

                {/* 收益率走势 / 总资产趋势（资产分析-账户资产-收益率趋势图同款下划线 tab） */}
                <div className="mt-5 flex items-end gap-6 border-b border-edge">
                  {([["return", "收益率走势"], ["asset", "总资产趋势"]] as const).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => setChartTab(key)}
                      className={`relative px-0.5 pb-2.5 transition-colors ${chartTab === key ? "text-[15px] font-bold text-ink" : "text-sm font-medium text-muted hover:text-ink"}`}
                    >
                      {label}
                      {chartTab === key && <i className="absolute inset-x-1 bottom-0 h-[2px] rounded-full bg-[#3297f6]" />}
                    </button>
                  ))}
                </div>

                {/* 跑赢基准条（多市场下拉，资产分析同款）+ 简单加权 */}
                <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg bg-bg-gray px-3 py-2 text-xs">
                  <div className="relative">
                    <button
                      type="button"
                      onClick={() => setBenchOpen((open) => !open)}
                      aria-expanded={benchOpen}
                      title="切换基准市场"
                      className="inline-flex items-center gap-1.5 text-ink-2 transition-colors hover:text-ink"
                    >
                      <i className="h-2 w-2 rounded-full bg-[#ef5b19]" />
                      <span className="font-semibold">我的</span>
                      <i className="ml-2 h-2 w-2 rounded-full bg-[#4a90d9]" />
                      <span className="font-semibold">{benchLabel}</span>
                      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className={`h-3 w-3 text-muted transition-transform ${benchOpen ? "rotate-180" : ""}`}><path d="m5 7 5 5 5-5" /></svg>
                      <b className={`tabular-nums ${benchDiff >= 0 ? "text-up" : "text-down"}`}>{Number.isFinite(benchDiff) ? `${benchDiff >= 0 ? "+" : ""}${benchDiff.toFixed(2)}%` : "—"}</b>
                    </button>
                    {benchOpen && (
                      <>
                        <div className="fixed inset-0 z-30" onClick={() => setBenchOpen(false)} />
                        <div className="absolute left-0 top-full z-40 mt-1 min-w-[150px] overflow-hidden rounded-xl border border-edge bg-white p-1 shadow-xl">
                          {BENCHMARKS.map((bench) => (
                            <button
                              key={bench.key}
                              type="button"
                              onClick={() => {
                                setBenchKey(bench.key);
                                setBenchOpen(false);
                              }}
                              className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs transition ${benchKey === bench.key ? "bg-[#3297f6]/15 font-bold text-[#3297f6]" : "text-ink hover:bg-bg-gray"}`}
                            >
                              <span>{bench.label}</span>
                              {benchKey === bench.key && <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className="h-3 w-3"><path d="m2.4 6.4 2.5 2.5 4.7-5.8" /></svg>}
                            </button>
                          ))}
                        </div>
                      </>
                    )}
                  </div>
                  <div className="relative">
                    <button
                      type="button"
                      onClick={() => setWeightOpen((open) => !open)}
                      aria-expanded={weightOpen}
                      title="加权方式"
                      className="inline-flex items-center gap-1 text-muted transition-colors hover:text-ink-2"
                    >
                      {weighting === "simple" ? "简单加权" : "时间加权"}
                      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" className={`h-3 w-3 transition-transform ${weightOpen ? "rotate-180" : ""}`}><path d="m5 7 5 5 5-5" /></svg>
                    </button>
                    {weightOpen && (
                      <>
                        <div className="fixed inset-0 z-30" onClick={() => setWeightOpen(false)} />
                        <div className="absolute right-0 top-full z-40 mt-1 min-w-[140px] overflow-hidden rounded-xl border border-edge-strong bg-white p-1 shadow-pop">
                          {WEIGHT_OPTIONS.map(([key, label]) => (
                            <button
                              key={key}
                              type="button"
                              onClick={() => {
                                setWeighting(key);
                                setWeightOpen(false);
                              }}
                              className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs transition ${weighting === key ? "bg-[#3297f6]/15 font-bold text-[#3297f6]" : "text-ink hover:bg-bg-gray"}`}
                            >
                              <span>{label}</span>
                              {weighting === key && <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className="h-3 w-3"><path d="m2.4 6.4 2.5 2.5 4.7-5.8" /></svg>}
                            </button>
                          ))}
                        </div>
                      </>
                    )}
                  </div>
                </div>

                {/* 图表（资产分析-账户资产-收益率趋势图同款 PnlTrendChart） */}
                {klineLoading && chartPoints.length < 2 ? (
                  <div className="quiet-loading mt-4 flex h-[330px] flex-col justify-center gap-4 rounded-2xl bg-bg-gray px-10">
                    {[92, 78, 64, 50].map((width, i) => (
                      <div key={i} className="h-4 animate-pulse rounded bg-white/50 dark:bg-white/10" style={{ width: `${width}%` }} />
                    ))}
                  </div>
                ) : (
                  <div className="mt-4">
                    <PnlTrendChart points={chartPoints} tab={chartTab} weighting={weighting} benchLabel={benchLabel} />
                  </div>
                )}
              </article>

            </section>

            <section className="mt-5 grid gap-5 xl:grid-cols-2">
              <article className="card p-5">
                <div className="flex items-center justify-between"><h2 className="text-base font-bold">全部盈亏排行榜</h2><span className="text-xs text-muted">更新至 {updatedAt.slice(5).replace("/", ".")}</span></div>
                <div className="mt-4 inline-grid grid-cols-2 gap-1 rounded-full border border-edge bg-bg-gray p-1 sm:mt-5 sm:grid sm:w-full">
                  <button type="button" data-capsule="off" aria-pressed={rankMode === "profit"} onClick={() => setRankMode("profit")} className={`min-h-9 min-w-[105px] rounded-full px-3 text-[13px] font-semibold transition-colors sm:py-2.5 ${rankMode === "profit" ? "bg-up-bg text-up" : "text-muted hover:text-ink"}`}>盈利 Top5</button>
                  <button type="button" data-capsule="off" aria-pressed={rankMode === "loss"} onClick={() => setRankMode("loss")} className={`min-h-9 min-w-[105px] rounded-full px-3 text-[13px] font-semibold transition-colors sm:py-2.5 ${rankMode === "loss" ? "bg-down-bg text-down" : "text-muted hover:text-ink"}`}>亏损 Top5</button>
                </div>
                <div {...rankSwipe} className="mt-3 space-y-1.5 sm:mt-5 sm:space-y-2" style={{ touchAction: "pan-y pinch-zoom" }}>
                  {ranking.length === 0 && <p className="py-8 text-center text-sm text-muted">暂无数据</p>}
                  {ranking.map((row, index) => (
                    <div key={row.id} className="relative flex min-h-[52px] items-center overflow-hidden rounded-xl px-3 sm:min-h-16 sm:px-4">
                      <div className={`absolute inset-y-0 right-0 rounded-xl ${rankMode === "profit" ? "bg-up-bg" : "bg-down-bg"}`} style={{ width: `${Math.max(20, Math.abs(row.pnl) / maxRank * 100)}%` }} />
                      <span className="relative mr-3 w-6 flex-none text-xs text-muted">{String(index + 1).padStart(2, "0")}</span>
                      <div className="relative flex min-w-0 flex-1 items-center gap-2">
                        <AdaptivePnlIdentity row={row} />
                      </div>
                      <strong className={`relative ml-3 max-w-[42%] flex-none text-right text-xs tabular-nums ${row.pnl >= 0 ? "text-up" : "text-down"}`}>{moneyDisp(row.pnl)}</strong>
                    </div>
                  ))}
                </div>
              </article>

              <article className="card p-5">
                <div className="flex items-center justify-between"><h2 className="text-base font-bold">股票盈亏明细</h2><span className="text-xs text-muted">{rows.length} 只</span></div>
                <div className="mt-4 inline-grid grid-cols-2 gap-1 rounded-full border border-edge bg-bg-gray p-1 sm:mt-5 sm:grid sm:w-full">
                  <button type="button" data-capsule="off" aria-pressed={detailMode === "profit"} onClick={() => setDetailMode("profit")} className={`min-h-9 min-w-[74px] rounded-full px-3 text-[13px] font-semibold transition-colors sm:py-2.5 ${detailMode === "profit" ? "bg-up-bg text-up" : "text-muted hover:text-ink"}`}>盈利</button>
                  <button type="button" data-capsule="off" aria-pressed={detailMode === "loss"} onClick={() => setDetailMode("loss")} className={`min-h-9 min-w-[74px] rounded-full px-3 text-[13px] font-semibold transition-colors sm:py-2.5 ${detailMode === "loss" ? "bg-down-bg text-down" : "text-muted hover:text-ink"}`}>亏损</button>
                </div>
                <div {...detailSwipe} className="mt-3 divide-y divide-edge sm:mt-5" style={{ touchAction: "pan-y pinch-zoom" }}>
                  {rows.length === 0 && <p className="py-8 text-center text-sm text-muted">暂无数据</p>}
                  {rows.map((row, index) => (
                    <div key={row.id} className="flex items-center gap-3 py-2.5 sm:gap-4 sm:py-3">
                      <span className="w-6 text-xs text-muted">{String(index + 1).padStart(2, "0")}</span>
                      <PnlStockIcon src={stockIcons[`${row.market.toUpperCase()}:${row.code.toUpperCase()}`]} name={row.name} market={row.market} code={row.code} />
                      <div className="min-w-0 flex-1"><AdaptivePnlIdentity row={row} /></div>
                      <strong className={`ml-2 max-w-[42%] flex-none text-right text-xs tabular-nums ${row.pnl >= 0 ? "text-up" : "text-down"}`}>{moneyDisp(row.pnl)}</strong>
                    </div>
                  ))}
                </div>
              </article>
            </section>

            <PnlCalendar
              title="盈亏日历"
              className="mt-5 card p-5"
              days={calDays}
              yearSummary={yearSummary}
              loading={klineLoading}
              month={calMonth}
              onMonthChange={(next) => {
                setCalMonth(next);
                savePnlCalendarPref({ month: next });
              }}
              view={calView}
              onViewChange={(next) => {
                setCalView(next);
                savePnlCalendarPref({ view: next });
              }}
              mode={calendarMode}
              onModeChange={(next) => {
                setCalendarMode(next);
                savePnlCalendarPref({ mode: next });
              }}
              market={calMarket}
              onMarketChange={(next) => {
                setCalMarket(next);
                savePnlCalendarPref({ market: next });
              }}
              formatAmount={calendarAmount}
              formatCompact={compactDisp}
              formatNarrow={narrowDisp}
              stockIcons={stockIcons}
              onDayClick={date => registeredCalendar ? setDayDetail({date, rows: registeredCalendar.details[date] ?? []}) : openDayDetail(date)}
              dayDetail={dayDetail}
              onDayDetailClose={() => setDayDetail(null)}
              renderMarketBadge={(row) => <MarketBadge market={row.market as PnlRow["market"]} code={row.code} />}
            />

            <section className="mt-5 card p-5">
              <div className="flex items-center justify-between"><h2 className="text-base font-bold">全部盈亏总结</h2><span className="text-xs text-muted">更新至 {updatedAt.slice(5).replace("/", ".")}</span></div>
              <div className="mt-5 flex gap-2">
                {["全部", "美股", "港股", "A股"].map((item) => (
                  <button aria-pressed={market === item}
                    key={item}
                    type="button"
                    onClick={() => setMarket(item)}
                    className={`flex-none rounded-full border px-3.5 py-1.5 text-xs font-semibold transition-colors ${market === item ? "border-edge-strong bg-white shadow-sm" : "bg-bg-gray text-muted hover:text-ink-2"}`}
                  >
                    {item}
                  </button>
                ))}
              </div>
              <div className="mt-6 flex items-end justify-between"><span className="text-sm text-muted">股票累计盈亏</span><strong className={`text-xl font-extrabold tracking-tight ${totalPnl >= 0 ? "text-up" : "text-down"}`}>{moneyDisp(totalPnl)}</strong></div>
              <div className="mt-5 grid grid-cols-2 overflow-hidden rounded-2xl text-white">
                <div className="bg-gradient-to-br from-[#ff6a21] to-[#ff4f08] p-5">
                  <span className="text-xs text-white/70">盈利 ↗</span>
                  <p className="mt-5 line-clamp-2 break-words font-semibold">{winners[0] ? `${winners[0].name}.${winners[0].market}` : "—"}</p>
                  <p className="text-base font-bold">{winners[0] ? moneyDisp(winners[0].pnl) : "—"}</p>
                </div>
                <div className="bg-gradient-to-br from-[#19c5a7] to-[#00aa91] p-5 text-right">
                  <span className="text-xs text-white/70">↘ 亏损</span>
                  <p className="mt-5 line-clamp-2 break-words font-semibold">{losers[0] ? `${losers[0].name}.${losers[0].market}` : "—"}</p>
                  <p className="text-base font-bold">{losers[0] ? moneyDisp(losers[0].pnl) : "—"}</p>
                </div>
              </div>
            </section>
          </>
        )}

        {/* 分享截图预览弹窗 */}
    {shareOpen && shareImage && (
      <div className="fixed inset-0 z-[10002] flex items-center justify-center bg-black/50 p-6">
        <div className="flex max-h-[92vh] w-full max-w-md flex-col overflow-hidden rounded-card border border-edge bg-white shadow-2xl">
          <div className="flex items-center justify-between border-b border-edge px-5 py-4">
            <h3 className="text-base font-bold">盈亏总额分享图</h3>
            <IconButton size="sm" type="button" onClick={() => setShareOpen(false)} label="关闭" className="">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" className="h-4 w-4"><path d="m6 6 12 12M18 6 6 18" /></svg>
            </IconButton>
          </div>
          <div className="flex-1 overflow-auto bg-bg-gray p-4">
            <img src={shareImage} alt="盈亏总额分享图" className="w-full rounded-xl" />
          </div>
          <div className="mt-5 flex justify-end gap-2.5 border-t border-edge px-5 py-4">
            <button type="button" onClick={() => void copyShare()} disabled={shareBusy !== null} title={shareBusy === "copy" ? "正在生成" : "复制分享图"} aria-label="复制分享图" className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-edge-strong bg-white px-4 text-[13px] font-semibold text-ink-2 transition-all duration-200 hover:bg-brand-hover hover:-translate-y-px active:scale-[.97] disabled:opacity-50 dark:border-white/10">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4"><rect x="8" y="8" width="11" height="11" rx="2" /><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2" /></svg>
              复制图片
            </button>
            <button type="button" onClick={() => void saveShare()} disabled={shareBusy !== null} title={shareBusy === "save" ? "正在生成" : "保存分享图"} aria-label="保存分享图" className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-edge-strong bg-white px-4 text-[13px] font-semibold text-ink-2 transition-all duration-200 hover:bg-brand-hover hover:-translate-y-px active:scale-[.97] disabled:opacity-50 dark:border-white/10">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4"><path d="M12 3v12m0 0 4-4m-4 4-4-4" /><path d="M5 19h14" /></svg>
              保存图片
            </button>
          </div>
        </div>
      </div>
    )}
    </div>
  );
}
