"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import {
  IconClock,
  IconArrowLeft,
  IconArrowUpRight,
  IconGauge,
  IconRefresh,
  IconAdjustmentsHorizontal,
  IconPlayerPause,
} from "@tabler/icons-react";
import { platformRequest, PlatformRequestError } from "@/lib/platformRequest";
import { accountReadHeaders } from "@/lib/privateReadContext";
import { clientRequestId } from "@/lib/randomId";
import AppSelect from "@/components/AppSelect";
import { KlineArchiveRecords, KlineMarketSelect, KlinePager, useKlinePage, type CatalogueItem, type ArchiveFilter } from "@/components/KlineArchiveControls";
import MarketIcon from "@/components/MarketIcon";
import MarketSourceIcon, { useMarketSourceIcons } from "@/components/MarketSourceIcon";
import { FlatCheckbox } from "@/components/HoldingColumnManager";
import SafeAssetImage from "@/components/SafeAssetImage";
import { ensureStockIcons, useAssetIcons } from "@/lib/useAssetIcons";
import { useMarketBadge } from "@/lib/useMarketBadge";
import { pickStockIcon } from "@/lib/stockIconKey";
import s from "./PrivateKlineArchive.module.css";

const API = "/api/fire/kline-archive";
const labels: Record<string, string> = { US: "美股", HK: "港股", CN: "A 股" };
const states: Record<string, string> = {
  ready: "等待设置",
  unconfigured: "未接入富途日线",
  changed: "行情来源已变化",
  unauthorized: "需重新授权",
  check_quota: "查询可用额度",
  quota_unknown: "未取得额度，稍后重试",
  reserved: "已保留前台额度，等待释放",
  waiting: "等待下轮",
  running: "采集中",
  calendar: "等待交易日历",
  calendar_US: "更新美股日历",
  calendar_HK: "更新港股日历",
  calendar_CN: "更新 A 股日历",
  busy: "等待空闲",
  current: "已更新",
  close: "更新收盘",
  gap: "补缺口",
  gap_wait: "等待复查",
  early: "回补早期",
  received: "已接收",
  retry: "稍后重试",
  pending_close: "等待收盘数据",
  limited: "已到可查边界",
  review: "复查近期",
  coalesced: "已合并",
};
type Config = {
  enabled: boolean;
  opportunistic: boolean;
  expandCatalog: boolean;
  startMinute: number;
  duration: number;
  dailyLimit: number | null;
  reserve: number;
};
type Target = { market: string; code: string; name?: string };
type Item = Target & {
  name: string;
  priority: number;
  listing_day: string | null;
  first_day: string | null;
  last_day: string | null;
  day_count: number;
  gaps: string[];
  state: string;
  last_attempt: string | null;
  identity_conflict: boolean;
  last_issue: string | null;
};
type Market = {
  market: string;
  total: number;
  stored: number;
  planned: number;
  updated: number;
  added: number;
  failures: number;
  missing: number;
};
type Total = { market: string; stored: number; bars: number; bytes: number; last_update: string | null };
const size = (bytes: number) => {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (bytes >= 1024 && i < units.length - 1) {
    bytes /= 1024;
    i++;
  }
  return bytes.toFixed(i === 0 ? 0 : 1) + " " + units[i];
};
type Data = {
  canManage: boolean;
  isCollector: boolean;
  providers?: Record<string, string>;
  owner: string;
  sourceRevision: string | null;
  revision: number;
  state: string;
  config: Config;
  totals: Total[];
  issues?: (Target & { identity_conflict: boolean })[];
  markets: Market[];
  items: Item[];
  lastRun: string | null;
  quota: { at: string; budget: number; used: number; left: number } | null;
  directory: Record<string, { at: string; count: number | null }>;
};
type Bar = { d: string; o: number; h: number; l: number; c: number; v: number | null };
type Series = { bars: Bar[]; count: number; first: string | null; last: string | null; item: Item | null };
const two = (v: number) => String(v).padStart(2, "0");
const hm = (v: number) => two(Math.floor(v / 60) % 24) + ":" + two(v % 60);
const num = (v: number) => v.toLocaleString("zh-CN");
const stamp = (date: string | null) =>
  date
    ? new Date(date).toLocaleString("zh-CN", {
        timeZone: "Asia/Shanghai",
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      })
    : "—";
const identity = (t: Target) => t.market + "." + t.code;
const errorText = (e: unknown) => (e instanceof Error ? e.message : "请求未完成");

function SecurityName({ item, icons }: { item: Target; icons: Record<string, string> }) {
  const badge = useMarketBadge(item.market, item.code);
  const suppliedName = item.name?.trim();
  const name = suppliedName?.toUpperCase() === item.code.toUpperCase() ? undefined : suppliedName;
  return (
    <span className={s.security}>
      <SafeAssetImage
        showFallbackWhileLoading={false}
        src={pickStockIcon(icons, item.market, item.code)}
        style={{ width: 32, height: 32 }}
        className={s.logo}
        fallback={<span className={s.initial}>{(name || item.code)[0]}</span>}
      />
      <span>
        {name && <b>{name}</b>}
        <span className={s.code}>
          <strong style={{ color: badge.bg }}>{badge.label || item.market}</strong> {item.code}
        </span>
      </span>
    </span>
  );
}

function CollectionSource({ label, providers }: { label:string; providers?: Record<string,string> }) {
  const icons = useMarketSourceIcons();
  const labels = {futu:"富途",yahoo:"Yahoo",tencent:"腾讯",eastmoney:"东方财富"};
  return <AppSelect ariaLabel={label} className={s.marketFilter} value="futu" onChange={()=>{}}
    options={Object.entries(labels).map(([value,name])=>({
      value, disabled:value!=="futu",
      label:value==="futu" ? name : name+" · "+(providers?.[value] ?? "未接入"),
      icon:<MarketSourceIcon source={value} src={icons[value]} className={s.providerIcon}/>,
    }))}/>;
}

function Sources({
  data,
  added,
  expanded,
  active,
}: {
  data: Data;
  added: number;
  expanded: boolean;
  active: boolean;
}) {
  const icons = useMarketSourceIcons(active);
  const q = data.quota,
    total = q ? q.used + q.left : 0,
    limit = q?.budget ?? 0;
  const providers = [
    ["futu", "富途"],
    ["yahoo", "Yahoo"],
    ["tencent", "腾讯"],
    ["eastmoney", "东方财富"],
  ];
  return (
    <>
      <section className={s.providers} aria-label="行情源">
        {providers.map(([id, name]) => (
          <div key={id}>
            <MarketSourceIcon source={id} src={icons[id]} className={s.providerIcon} />
            <div>
              <b>{name}</b>
              <small>{data.providers?.[id] || "未接入"}</small>
            </div>
          </div>
        ))}
      </section>
      {expanded && (
        <section className={s.quota} title={"最近读取 " + stamp(q?.at || null)}>
          <div className={s.inline}>
            <span className={s.gauge}>
              <IconGauge size={24} />
            </span>
            <div>
              <b>富途历史额度</b>
              <small>{q ? "近 7 天 · 剩余 " + num(q.left) + " 只" : "暂未取得"}</small>
            </div>
          </div>
          <div>
            <div className={s.line}>
              <span>已使用</span>
              <b>
                {q ? num(q.used) : "—"} <small>/ {q ? num(total) : "—"}</small>
              </b>
            </div>
            <div className={s.track}>
              <i style={{ width: (q && total ? (q.used / total) * 100 : 0) + "%" }} />
            </div>
          </div>
          <div>
            <div className={s.line}>
              <span>今日新增 / 预算</span>
              <b>
                {added} <small>/ {q ? limit : "—"} 只</small>
              </b>
            </div>
            <div className={s.units}>
              {Array.from({ length: limit > 12 || limit === 0 ? 1 : limit }, (_, i) => (
                <i key={i}>
                  <span
                    style={{
                      width:
                        (limit > 12 ? Math.min(100, (100 * added) / limit) : limit && i < added ? 100 : 0) + "%",
                    }}
                  />
                </i>
              ))}
            </div>
          </div>
        </section>
      )}
    </>
  );
}

function Candles({ series }: { series: Series }) {
  const [period, setPeriod] = useState(0);
  const [offset, setOffset] = useState(0);
  const [zoom, setZoom] = useState<number | null>(null);
  const chart = useRef<SVGSVGElement>(null);
  const contacts = useRef(new Map<number,number>());
  const gesture = useRef<{ end:number; count:number; start:number; distance:number } | null>(null);
  const [focus, setFocus] = useState<number | null>(null);
  const [cursorY, setCursorY] = useState(0);
  const bars = useMemo(() => {
    if (period === 0) return series.bars;
    const result: Bar[] = [];
    let previous = "";
    for (const bar of series.bars) {
      let id = bar.d.slice(0, period === 3 ? 4 : 7);
      if (period === 1) {
        const day = new Date(bar.d + "T00:00:00Z");
        day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 6) % 7));
        id = day.toISOString().slice(0, 10);
      }
      if (id !== previous) {
        result.push({ ...bar });
        previous = id;
        continue;
      }
      const p = result[result.length - 1];
      p.h = Math.max(p.h, bar.h);
      p.l = Math.min(p.l, bar.l);
      p.d = bar.d;
      p.c = bar.c;
      p.v = p.v == null || bar.v == null ? null : p.v + bar.v;
    }
    return result;
  }, [period, series]);
  const count = Math.min(bars.length,zoom ?? [58,46,36,28][period]);
  const end = Math.min(bars.length,Math.max(count,bars.length-offset));
  const zoomAt = useCallback((oldCount:number, oldEnd:number, ratio:number, next:number) => {
    const size=Math.min(bars.length,900,Math.max(period===3 ? 2 : 6,Math.round(next)));
    const from=oldEnd-oldCount;
    const nextEnd=Math.min(bars.length,Math.max(size,Math.round(from+oldCount*ratio-size*ratio)+size));
    setZoom(size);
    setOffset(bars.length-nextEnd);
    setFocus(null);
  },[bars.length,period]);
  useEffect(()=>{
    const node=chart.current;
    if(!node || !count) return;
    const wheel=(event:WheelEvent)=>{
      if (Math.abs(event.deltaX)>Math.abs(event.deltaY)) {
        event.preventDefault();
        setOffset(Math.max(0,Math.min(bars.length-count,offset+Math.round(event.deltaX/15))));
        setFocus(null);
        return;
      }
      if (!event.deltaY) return;
      const box=node.getBoundingClientRect();
      if (!box.width) return;
      event.preventDefault();
      zoomAt(count,end,Math.max(0,Math.min(1,(event.clientX-box.left)/box.width)),count*(event.deltaY<0?.85:1.18));
    };
    node.addEventListener("wheel",wheel,{passive:false});
    return ()=>node.removeEventListener("wheel",wheel);
  },[bars.length,count,end,offset,zoomAt]);
  if (!bars.length) return <p className={s.note}>暂无日线</p>;
  const shown = bars.slice(Math.max(0, end - count), end);
  const selected = shown[focus ?? shown.length - 1] || shown[shown.length - 1];
  const max = Math.max(...shown.map((b) => b.h)),
    min = Math.min(...shown.map((b) => b.l));
  const y = (v: number) => (min === max ? 90 : 10 + (158 * (max - v)) / (max - min));
  const dx = 610 / shown.length;
  const point = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    if (!r.width || !r.height) return;
    setFocus(Math.min(shown.length - 1, Math.max(0, Math.floor(((e.clientX - r.left) * shown.length) / r.width))));
    setCursorY(Math.min(168, Math.max(10, ((e.clientY - r.top) * 178) / r.height)));
  };
  const begin = (event:React.PointerEvent<SVGSVGElement>) => {
    if (event.pointerType==="mouse" && event.button!==0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    contacts.current.set(event.pointerId,event.clientX);
    const points=[...contacts.current.values()];
    gesture.current={end,count,start:points[0],distance:points.length===2?Math.abs(points[0]-points[1]):0};
    point(event);
  };
  const move = (event:React.PointerEvent<SVGSVGElement>) => {
    const captured=gesture.current;
    if (!captured || !contacts.current.has(event.pointerId)) {point(event);return;}
    contacts.current.set(event.pointerId,event.clientX);
    const points=[...contacts.current.values()];
    const box=event.currentTarget.getBoundingClientRect();
    if (!box.width) return;
    if(points.length===2 && captured.distance>0) {
      const scale=Math.max(10,Math.abs(points[0]-points[1]));
      const ratio=Math.max(0,Math.min(1,((points[0]+points[1])/2-box.left)/box.width));
      zoomAt(captured.count,captured.end,ratio,captured.count*captured.distance/scale);
    } else if(points.length===1 && !captured.distance && Math.abs(event.clientX-captured.start)>4) {
      const step=Math.round((event.clientX-captured.start)*count/box.width);
      setOffset(Math.max(0,Math.min(bars.length-count,bars.length-captured.end+step)));
      setFocus(null);
    }
  };
  const finish = (event:React.PointerEvent<SVGSVGElement>) => {
    contacts.current.delete(event.pointerId);
    if (!contacts.current.size) gesture.current=null;
    if (event.type==="pointercancel") setFocus(null);
  };
  const price = (max - ((cursorY - 10) * (max - min)) / 158).toFixed(
    shown.some((b) => b.c !== Number(b.c.toFixed(2))) ? 3 : 2,
  );
  return (
    <div className={s.stack}>
      <div className={s.line}>
        <div className={s.tabs}>
          {["日 K", "周 K", "月 K", "年 K"].map((v, i) => (
            <button
              key={v}
              type="button"
              aria-pressed={period === i}
              onClick={() => {
                setPeriod(i);
                setOffset(0);
                setZoom(null);
                setFocus(null);
              }}
            >
              {v}
            </button>
          ))}
        </div>
        <small>不复权</small>
      </div>
      <div className={s.readout}>
        <b>{selected.d}</b>
        <span>开 {selected.o}</span>
        <span>高 {selected.h}</span>
        <span>低 {selected.l}</span>
        <span>收 {selected.c}</span>
      </div>
      <div className={s.chart}>
        <svg
          ref={chart}
          viewBox="0 0 610 178"
          preserveAspectRatio="none"
          role="img"
          aria-label={shown[0].d + " 至 " + shown[shown.length - 1].d + "，最高 " + max + "，最低 " + min}
          tabIndex={0}
          onPointerMove={move}
          onPointerDown={begin}
          onPointerUp={finish}
          onPointerCancel={finish}
          onKeyDown={event=>{
            if (event.key!=="ArrowLeft" && event.key!=="ArrowRight") return;
            event.preventDefault();
            setOffset(Math.max(0,Math.min(bars.length-count,offset+(event.key==="ArrowLeft"?1:-1))));
            setFocus(null);
          }}
          onPointerLeave={(e) => {
            if (e.pointerType !== "touch") setFocus(null);
          }}
        >
          {[10, 62, 115, 168].map((t) => (
            <line key={t} x1="0" x2="610" y1={t} y2={t} stroke="var(--edge)" />
          ))}
          {shown.map((b, i) => {
            const x = (i + 0.5) * dx,
              w = Math.min(13, dx * 0.65);
            return (
              <g key={b.d} fill={b.c >= b.o ? "var(--up)" : "var(--green)"}>
                {i > 0 && series.item?.gaps.some((day) => day > shown[i - 1].d && day < b.d) && (
                  <path
                    d={"M" + i * dx + " 6V172"}
                    stroke="var(--stripe)"
                    strokeDasharray="3 4"
                    vectorEffect="non-scaling-stroke"
                  >
                    <title>此处有缺口</title>
                  </path>
                )}
                <path
                  d={"M" + x + " " + y(b.h) + "V" + y(b.l)}
                  stroke={b.c >= b.o ? "var(--up)" : "var(--green)"}
                  vectorEffect="non-scaling-stroke"
                />
                <rect
                  x={x - w / 2}
                  y={y(Math.max(b.o, b.c))}
                  width={w}
                  height={Math.max(1, Math.abs(y(b.c) - y(b.o)))}
                />
                <rect
                  x={i * dx}
                  y="0"
                  width={dx}
                  height="178"
                  fill={focus === i ? "var(--neutral)" : "transparent"}
                />
              </g>
            );
          })}
          {focus !== null && (
            <path
              data-crosshair="true"
              pointerEvents="none"
              d={"M" + (focus + 0.5) * dx + " 0V178M0 " + cursorY + "H610"}
              stroke="var(--muted)"
              strokeDasharray="4 3"
              vectorEffect="non-scaling-stroke"
            />
          )}
        </svg>
        <small className={s.axis}>
          <span style={{ visibility: focus !== null && cursorY < 26 ? "hidden" : "visible" }}>{max}</span>
          <span style={{ visibility: focus !== null && cursorY > 151 ? "hidden" : "visible" }}>{min}</span>
          {focus !== null && (
            <span className={s.price} style={{ top: (cursorY / 178) * 100 + "%" }}>
              {price}
            </span>
          )}
        </small>
      </div>
      <small className={s.chartRange}>
        <span><time dateTime={shown[0].d}>{shown[0].d}</time>{shown.length>1 && <> 至 <time dateTime={shown[shown.length-1].d}>{shown[shown.length-1].d}</time></>}</span>
        <span aria-hidden="true">·</span><span>{num(shown.length)} 根</span>
      </small>
    </div>
  );
}

function CompareDates({
  owner,
  source,
  target,
  onRetire,
}: {
  owner: string;
  source: string;
  target: Target;
  onRetire: () => void;
}) {
  const [year, setYear] = useState(String(new Date().getFullYear()));
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const cancel = useRef<AbortController | null>(null);
  useEffect(() => () => cancel.current?.abort(), []);
  const submit = async () => {
    if (cancel.current) return;
    const c = new AbortController();
    cancel.current = c;
    setBusy(true);
    setMessage("");
    try {
      const result = await platformRequest<{ through: string; onlyYahoo: string[]; onlyLocal: string[] }>(
        API + "/compare",
        {
          method: "POST",
          headers: { ...accountReadHeaders(owner), "Content-Type": "application/json" },
          body: JSON.stringify({ ...target, source, year: Number(year) }),
          signal: c.signal,
        },
      );
      if (c.signal.aborted) return;
      const summary = [
        result.onlyYahoo.length ? "仅 Yahoo 有 " + result.onlyYahoo.join("、") : "",
        result.onlyLocal.length ? "仅本地有 " + result.onlyLocal.join("、") : "",
      ]
        .filter(Boolean)
        .join("。");
      setMessage(year + " 年截至 " + result.through + "，" + (summary || "两边的交易日期一致。"));
    } catch (e) {
      if (c.signal.aborted) return;
      if (e instanceof PlatformRequestError && [401, 403].includes(e.status || 0)) onRetire();
      else setMessage(errorText(e));
    } finally {
      cancel.current = null;
      if (!c.signal.aborted) setBusy(false);
    }
  };
  return (
    <details className={s.compare}>
      <summary>用 Yahoo 对照交易日期</summary>

      <form
        className={s.inline}
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <input
          aria-label="对照年份"
          type="number"
          required
          min={1970}
          max={new Date().getFullYear()}
          value={year}
          disabled={busy}
          onChange={(e) => {
            setYear(e.target.value);
            setMessage("");
          }}
        />
        <button type="submit" disabled={busy}>
          {busy ? "对照中…" : "对照日期"}
        </button>
      </form>
      {message && (
        <p role="status" className={s.note}>
          {message}
        </p>
      )}
    </details>
  );
}

function Detail({
  active,
  readRevision,
  expectedCount,
  expectedLastDay,
  action,
  icons,
  compare,
  owner,
  source,
  target,
  onRetire,
}: {
  active: boolean;
  readRevision: number;
  expectedCount?: number;
  expectedLastDay?: string | null;
  icons: Record<string, string>;
  action: React.ReactNode;
  compare: boolean;
  owner: string;
  source: string;
  target: Target;
  onRetire: () => void;
}) {
  const [series, setSeries] = useState<Series | null>(null);
  const [error, setError] = useState("");
  const retire = useRef(onRetire);
  retire.current = onRetire;
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const query = new URLSearchParams({ market: target.market, code: target.code, source });
    platformRequest<Series>(API + "/series?" + query, {
      headers: accountReadHeaders(owner),
      signal: controller.signal,
    })
      .then((value) => {
        if (!controller.signal.aborted) {
          setSeries(value);
          setError("");
        }
      })
      .catch((e) => {
        if (controller.signal.aborted) return;
        if (e instanceof PlatformRequestError) {
          if ([401, 403].includes(e.status || 0)) retire.current();
          if (e.status === 409) setSeries(null);
        }
        setError(errorText(e));
      });
    return () => controller.abort();
  }, [active, owner, source, target.market, target.code, readRevision, expectedCount, expectedLastDay]);
  return (
    <section className={`${s.panel} ${s.detailPanel}`} aria-label="证券 K 线">
      <div className={s.line}>
        <h3>
          <SecurityName item={{ ...target, name: series?.item?.name || target.name }} icons={icons} />
        </h3>
        {action}
      </div>
      <div className={s.metadata}>
        <small>
          上市日期（参考）<b>{series?.item?.listing_day || "—"}</b>
        </small>
        <small>
          历史范围<b>{series?.first ? series.first + " 至 " + series.last : "—"}</b>
        </small>
        <small>
          日 K<b>{series ? num(series.count) + " 根" : "—"}</b>
        </small>
      </div>
      {error && <p role="alert">{error}</p>}
      {series ? (
        <Candles series={series} />
      ) : (
        !error && (
          <small className="quiet-loading" role="status">
            正在读取历史记录…
          </small>
        )
      )}
      {series?.item?.listing_day && series.first && series.item.listing_day < series.first && (
        <small>早期历史待查</small>
      )}
      {!!series?.item?.gaps.length && (
        <details className={s.compare}>
          <summary>缺失日期 · {series.item.gaps.length} 天</summary>
          <p className={s.dates}>{series.item.gaps.join("、")}</p>
        </details>
      )}
      {compare &&
        series?.item &&
        (series.item.gaps.length > 0 ||
          series.item.last_issue ||
          !series.first ||
          (series.item.listing_day && series.item.listing_day < series.first)) && (
          <CompareDates owner={owner} target={target} source={source} onRetire={onRetire} />
        )}
    </section>
  );
}

function Plan({ data, save, disabled }: { data: Data; save: (cfg: Config) => void; disabled: boolean }) {
  const [draft, set] = useState(data.config);
  const startTimeId = useId();
  const timeOptions = useMemo(
    () =>
      [...new Set([...Array.from({ length: 288 }, (_, index) => index * 5), draft.startMinute])]
        .sort((a, b) => a - b)
        .map((value) => ({ value: String(value), label: hm(value) })),
    [draft.startMinute],
  );
  return (
    <form
      className={s.panel}
      onSubmit={(e) => {
        e.preventDefault();
        save(draft);
      }}
    >
      <div className={s.line}>
        <h3>更新计划</h3>
        <small>北京时间 · 富途 OpenD</small>
      </div>
      <div className={s.formGrid}>
        <div className={s.timeField}>
          <small>默认行情源</small>
          <CollectionSource label="默认行情源" providers={data.providers}/>
        </div>
        <div className={s.timeField}>
          <label htmlFor={startTimeId}>开始时间</label>
          <div className={s.timeInput}>
            <input
              id={startTimeId}
              type="time"
              required
              value={hm(draft.startMinute)}
              onChange={(e) => {
                if (e.target.value) {
                  const [hour, minute] = e.target.value.split(":").map(Number);
                  set((current) => ({ ...current, startMinute: hour * 60 + minute }));
                }
              }}
            />
            <AppSelect
              ariaLabel="选择时间"
              className={s.timeButton}
              triggerContent={<IconClock size={15} aria-hidden="true" />}
              value={draft.startMinute}
              options={timeOptions}
              onChange={(value) => set((current) => ({ ...current, startMinute: Number(value) }))}
            />
          </div>
        </div>
        {(
          [
            ["duration", "补采时长（分钟）", 5, 180],
            ["dailyLimit", "新增上限（只）", 0, 10000],
            ["reserve", "保留额度（只）", 0, 10000],
          ] as const
        ).map(([k, label, min, max]) => (
          <label key={k}>
            {label}
            <input
              required={k !== "dailyLimit"}
              placeholder={k === "dailyLimit" ? "自动" : undefined}
              type="number"
              value={draft[k] ?? ""}
              min={min}
              max={max}
              onChange={(e) =>
                set({ ...draft, [k]: k === "dailyLimit" && !e.target.value ? null : Number(e.target.value) })
              }
            />
          </label>
        ))}
      </div>
      <FlatCheckbox
        checked={draft.opportunistic}
        onChange={() => set((current) => ({ ...current, opportunistic: !current.opportunistic }))}
        label="日常使用时顺带补齐已请求过的证券"
        stretch={false}
      />
      <FlatCheckbox
        checked={draft.expandCatalog}
        onChange={() => set((current) => ({ ...current, expandCatalog: !current.expandCatalog }))}
        label="从富途更新美股、港股和 A 股目录，按批扩展"
        stretch={false}
      />
      <small>收盘后优先更新持仓、自选和历史成交。新增量按剩余额度自动调整，上限留空即可。</small>
      <div className={s.line}>
        <FlatCheckbox
          checked={draft.enabled}
          onChange={() => set((current) => ({ ...current, enabled: !current.enabled }))}
          label="启用计划"
          stretch={false}
        />
        <button className={s.primary} disabled={disabled} type="submit">
          保存计划
        </button>
      </div>
    </form>
  );
}

export default function PrivateKlineArchive({ ownerId, active = true, standalone = false, initialTab = "行情数据库" }: {
  ownerId: string; active?: boolean; standalone?: boolean; initialTab?: string;
}) {
  const [data, setData] = useState<Data | null>(null);
  const [tab, setTab] = useState(initialTab);
  const [editing, setEditing] = useState(false);
  const [search, setSearch] = useState("");
  const [term, setTerm] = useState("");
  const overviewRevision = useRef(-1);
  const [target, setTarget] = useState<CatalogueItem | null>(null);
  const [market, setMarket] = useState("");
  const [page, setPage] = useState(1);
  const [archiveFilter, setArchiveFilter] = useState<ArchiveFilter>({market:"",day:"",page:1});
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [refresh, setRefresh] = useState(0);
  const writer = useRef<AbortController | null>(null);
  const pending = useRef<{ key: string; id: string } | null>(null);
  useEffect(() => {
    if (term === search.trim()) return;
    const timer = window.setTimeout(() => {setTerm(search.trim());setPage(1);},220);
    return () => window.clearTimeout(timer);
  },[term,search]);
  const needOverview = !data || tab === "行情数据库";
  const directoryQuery = useMemo(() => new URLSearchParams({view:"securities",search:term,market,page:String(page)}).toString(),[term,market,page]);
  const catalogue = useKlinePage<CatalogueItem>(active && tab === "证券详情",ownerId,data?.sourceRevision,directoryQuery,refresh);
  const { stockIcons } = useAssetIcons(["stock"]);
  const items = catalogue.data?.items;
  const firstItem = catalogue.ready ? items?.[0] : undefined;
  useEffect(() => {
    if (firstItem) setTarget(current => {
      if (current && (!market || current.market === market) && (!term ||
        (current.code + " " + (current.name ?? "")).toUpperCase().includes(term.toUpperCase()))) return current;
      return firstItem;
    });
  },[firstItem,market,term]);
  useEffect(()=>{
    if (tab === "已归档" && data && !data.isCollector) setTab("行情数据库");
  },[tab,data]);
  const visible = useMemo(
    () => (tab === "证券详情" ? [...(items || []), ...(target ? [target] : [])] : []),
    [tab, items, target],
  );
  const iconKeys = JSON.stringify(visible.map(({ market, code }) => ({ market, code })));
  useEffect(() => {
    if (active && iconKeys !== "[]") void ensureStockIcons(JSON.parse(iconKeys));
  }, [active, iconKeys]);
  const invalidate = () => {
    setTarget(null);
    setData(null);
    setError("权限或行情来源已变化，请重新读取。");
  };
  useEffect(() => () => writer.current?.abort(), []);
  useEffect(() => {
    if (!active || (!needOverview && overviewRevision.current === refresh)) {setLoading(false);return;}
    let cancel: AbortController | undefined;
    const load = async () => {
      if (document.hidden) return;
      cancel?.abort();
      const controller = new AbortController();
      cancel = controller;
      overviewRevision.current = refresh;
      setLoading(true);
      try {
        const value = await platformRequest<Data>(API, {
          headers: accountReadHeaders(ownerId),
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (value.owner !== ownerId) {
          invalidate();
          return;
        }

        setData(value);
        setError("");
      } catch (e) {
        if (controller.signal.aborted) return;
        if (e instanceof PlatformRequestError && [401, 403].includes(e.status || 0)) invalidate();
        setError(errorText(e));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    const timer = setTimeout(load, 0);
    const periodic = editing || !needOverview ? undefined : setInterval(load, 30000);
    const visible = () => {
      if (document.hidden) cancel?.abort();
      else void load();
    };
    document.addEventListener("visibilitychange", visible);
    return () => {
      clearTimeout(timer);
      clearInterval(periodic);
      cancel?.abort();
      document.removeEventListener("visibilitychange", visible);
    };
  }, [active, ownerId, needOverview, refresh, editing]);
  const change = async (input: Record<string, unknown>) => {
    if (!data?.sourceRevision || writer.current) return;
    const req = { ...input, sourceRevision: data.sourceRevision, revision: data.revision };
    const key = JSON.stringify(req);
    if (pending.current?.key !== key) pending.current = { key, id: clientRequestId() };
    const id = pending.current.id;
    const c = new AbortController();
    writer.current = c;
    setSaving(true);
    setError("");
    setNote("");
    try {
      const receipt = await platformRequest<{ requestId: string }>(API, {
        method: "POST",
        headers: { ...accountReadHeaders(ownerId), "Content-Type": "application/json" },
        body: JSON.stringify({ ...req, requestId: id }),
        signal: c.signal,
      });
      if (c.signal.aborted) return;
      if (receipt.requestId !== id) throw new Error("回执编号不一致，请刷新。");
      pending.current = null;
      setNote(input.action === "save" ? "计划已更新" : "已登记");
      if (input.action === "save") setEditing(false);
      setRefresh((v) => v + 1);
    } catch (e) {
      if (c.signal.aborted) return;
      if (e instanceof PlatformRequestError && [401, 403].includes(e.status || 0)) invalidate();
      setError(errorText(e));
    } finally {
      writer.current = null;
      if (!c.signal.aborted) setSaving(false);
    }
  };
  const markets = data?.markets || [],
    cfg = data?.config,
    totals = data?.totals || [];
  const sum = (key: "planned" | "updated" | "added" | "failures" | "missing") =>
    markets.reduce((n, m) => n + m[key], 0);
  const total = (key: "bars" | "stored" | "bytes") => totals.reduce((n, m) => n + m[key], 0);
  const last = totals
    .map((t) => t.last_update)
    .filter((d): d is string => !!d)
    .sort()
    .at(-1);
  const ready = Boolean(data?.sourceRevision);
  const open = (item: CatalogueItem) => setTarget(item);
  const current = target ?? firstItem;
  const focus = current && (catalogue.ready ? items?.find(i=>identity(i)===identity(current)) : undefined) || current;
  const tabKey = tab === "证券详情" ? "securities" : tab === "已归档" ? "archived" : "";
  const standaloneHref = "/kline-archive/standalone" + (tabKey ? "?view=" + tabKey : "");
  const issues = data?.issues || [];
  const planOpen = editing && !!cfg && data?.canManage;
  const editPlan = (
    <button type="button" aria-expanded={!!planOpen} onClick={() => setEditing((v) => !v)}>
      <IconAdjustmentsHorizontal size={16} />
      {planOpen ? "收起计划" : "更新计划"}
    </button>
  );
  return (
    <div className={s.root}>
      <div className={s.line}>
        <div className={s.tabs}>
          {["行情数据库", "证券详情", ...(data?.isCollector ? ["已归档"] : [])].map((t) => (
            <button
              type="button"
              key={t}
              aria-pressed={tab === t}
              onClick={() => {
                setTab(t);
                setNote("");
                setEditing(false);
              }}
            >
              {t}
            </button>
          ))}
        </div>
        <div className={s.inline}>
          <a href={standalone ? "/kline-archive" : standaloneHref} className={s.standalone}
            title={standalone ? "返回工作区" : "独立页面"} aria-label={standalone ? "返回工作区" : "独立打开行情数据库"}>
            {standalone ? <IconArrowLeft size={17} aria-hidden="true"/> : <IconArrowUpRight size={17} aria-hidden="true"/>}
          </a>
          <button type="button" disabled={loading} onClick={() => setRefresh((v) => v + 1)} aria-label="刷新">
            <IconRefresh size={16} />
          </button>
        </div>
      </div>
      {error && (
        <p role="alert" className={s.notice}>
          {error}
        </p>
      )}
      {note && (
        <div role="status" className={s.feedback}>
          {note}
        </div>
      )}
      {!data && !error && (
        <p className={s.note + " quiet-loading"} role="status">
          正在读取…
        </p>
      )}
      {data && (
        <>
          {!ready && data.canManage && (
            <div className={s.notice}>请在「交易 · 富途」配置 OpenD，并在「行情源」接入日线和额度权限。</div>
          )}
          {tab === "行情数据库" ? (
            <>
              <div className={s.cards}>
                <section className={s.hero}>
                  <div className={s.inline}>
                    <b>日 K 总量</b>
                    <span className={s.pill}>不复权</span>
                  </div>
                  <div>
                    <strong>{num(total("bars"))}</strong>
                    <span> 根</span>
                  </div>
                  <small>最近更新　{stamp(last || null)}</small>
                  <div className={s.art} aria-hidden="true">
                    <i />
                    <i />
                    <i>
                      <em />
                      <em />
                      <em />
                      <em />
                    </i>
                  </div>
                </section>
                <section className={s.panel}>
                  <div className={s.line}>
                    <h3>已收录</h3>
                    <span className={s.pill}>富途日线</span>
                  </div>
                  <div className={s.line}>
                    <span>证券数量</span>
                    <b>{num(total("stored"))} 只</b>
                  </div>
                  <div className={s.line}>
                    <span>日线净存储</span>
                    <b>{size(total("bytes"))}</b>
                  </div>
                </section>
              </div>
              <section className={s.panel}>
                <div className={s.line}>
                  <h3>{markets.length ? "市场覆盖" : "各市场收录"}</h3>
                  <small>{markets.length ? "已收录 / 当前目录" : "证券数量 · 日 K 总量"}</small>
                </div>
                {Object.entries(labels).map(([id, label]) => {
                  const m = markets.find((row) => row.market === id);
                  const info = totals.find((row) => row.market === id);
                  const stored = info?.stored || 0;
                  const percent = m?.total ? (100 * stored) / m.total : 0;
                  return (
                    <div className={s.coverage} key={id}>
                      <b className={s.venue}>
                        <MarketIcon market={id} size={22} />
                        {label}
                      </b>
                      <span>
                        {num(stored)}
                        {m && <small> / {num(m.total)}</small>} 只
                      </span>
                      {markets.length > 0 && (
                        <div className={s.coverbar}>
                          <div className={s.track}>
                            <i style={{ width: percent + "%" }} />
                          </div>
                          <b>{m?.total ? percent.toFixed(1) + "%" : "—"}</b>
                        </div>
                      )}
                      <span>
                        {num(info?.bars || 0)} <small>根</small>
                      </span>
                    </div>
                  );
                })}
              </section>
              {cfg && data.canManage && (
                <>
                  <section className={s.panel}>
                    <div className={s.line}>
                      <div className={s.stack}>
                        <div className={s.inline}>
                          <h3>
                            {!ready
                              ? states[data.state] || "未接入"
                              : !cfg.enabled
                                ? "计划未启用"
                                : states[data.state] || "等待处理"}
                          </h3>
                          {data.isCollector && sum("planned") > 0 && (
                            <button type="button" className={s.pill} onClick={()=>{
                              const day = data.lastRun ? new Intl.DateTimeFormat("sv-SE",{
                                timeZone:"Asia/Shanghai",year:"numeric",month:"2-digit",day:"2-digit",
                              }).format(new Date(data.lastRun)) : "";
                              setArchiveFilter({market:"",day,page:1});
                              setTab("已归档");
                            }}>
                              本批 {num(sum("updated"))} / {num(sum("planned"))} 只
                            </button>
                          )}
                        </div>
                        <small className={s.schedule}>
                          <IconClock size={15} aria-hidden="true" />
                          <span>北京时间 {hm(cfg.startMinute)}–{hm(cfg.startMinute + cfg.duration)}
                          {cfg.opportunistic ? " · 日常顺补" : ""}</span>
                        </small>
                      </div>
                      <div className={s.inline}>
                        {editPlan}
                        {cfg.enabled && !planOpen && (
                          <button
                            type="button"
                            disabled={saving || !ready}
                            onClick={() => void change({ action: "save", ...cfg, enabled: false })}
                          >
                            <IconPlayerPause size={16} />
                            暂停补采
                          </button>
                        )}
                      </div>
                    </div>
                    {data.isCollector && (issues.length > 0 || sum("failures") + sum("missing") > 0) && (
                      <div className={s.issues}>
                        <small>
                          {[
                            sum("missing") ? "待补 " + sum("missing") + " 只" : "",
                            sum("failures") ? "重试 " + sum("failures") + " 只" : "",
                            issues.some((i) => i.identity_conflict) ? "证券标识变化" : "",
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </small>
                        {issues.slice(0, 4).map((i) => (
                          <button
                            type="button"
                            key={identity(i)}
                            onClick={() => {
                              setSearch(i.code);
                              open(i);
                              setTab("证券详情");
                            }}
                          >
                            {i.code}
                          </button>
                        ))}
                      </div>
                    )}
                  </section>
                  {planOpen && (
                    <Plan
                      key={data.sourceRevision + "-" + data.revision}
                      data={data}
                      disabled={!ready || saving}
                      save={(v) => void change({ action: "save", ...v })}
                    />
                  )}
                  {data.isCollector && (
                    <Sources data={data} added={sum("added")} expanded={!!planOpen} active={active} />
                  )}
                </>
              )}
            </>
          ) : tab === "已归档" ? null : (
            <div className={s.explorer}>
              <section className={`${s.panel} ${s.cataloguePanel}`} aria-label="证券列表">
                <form
                  className={s.lookup}
                  onSubmit={(e) => {
                    e.preventDefault();
                    const query = search.trim().toUpperCase();
                    if (!query || !catalogue.ready || term !== search.trim()) return;
                    const matches = (items ?? []).filter(
                      (i) => i.code === query || i.name?.toUpperCase().includes(query),
                    );
                    const found = matches.find((i) => i.market === market) || matches[0];
                    if (found) open(found);
                    else if (data.canManage && market && /^[A-Z0-9._-]+$/.test(query)) open({ market, code: query });
                  }}
                >
                  <input
                    aria-label="名称/代码"
                    maxLength={40}
                    placeholder="名称/代码"
                    type="search"
                    value={search}
                    onChange={(e) => {
                      setSearch(e.target.value);
                    }}
                  />
                  <div className={s.inline}>
                    <KlineMarketSelect value={market} label="按市场筛选" onChange={value=>{setMarket(value);setPage(1);}} />
                    {term && market && data.canManage && <button type="submit" disabled={!ready || !catalogue.ready}>查看</button>}
                  </div>
                </form>
                {catalogue.error && <small role="alert">{catalogue.error}</small>}
                <div className={s.list} aria-busy={!catalogue.ready && !catalogue.error}>
                  {catalogue.ready && items?.length === 0 && <small>暂无记录</small>}
                  {items?.map((i) => (
                    <button
                      type="button"
                      key={identity(i)}
                      aria-pressed={!!current && identity(i) === identity(current)}
                      onClick={() => open(i)}
                    >
                      <SecurityName item={i} icons={stockIcons} />
                    </button>
                  ))}
                </div>
                {catalogue.data && <KlinePager {...catalogue.data} label="证券列表分页" busy={!catalogue.ready} onChange={setPage}/>}
              </section>
              {current && data.sourceRevision && (
                <Detail
                  key={[identity(current), data.sourceRevision, data.isCollector].join("-")}
                  active={active}
                  readRevision={refresh}
                  expectedCount={current.day_count}
                  expectedLastDay={current.last_day}
                  owner={ownerId}
                  source={data.sourceRevision}
                  target={current}
                  icons={stockIcons}
                  compare={data.isCollector && data.providers?.yahoo === "日期对照"}
                  onRetire={invalidate}
                  action={
                    data.canManage && (
                      <div className={s.inline}>
                      <CollectionSource label="本次补齐行情源" providers={data.providers}/>
                      <button
                        type="button"
                        disabled={saving || !ready || !cfg?.enabled || focus?.identity_conflict}
                        onClick={() =>
                          void change({ action: "request", market: current.market, code: current.code })
                        }
                      >
                        手动补齐
                      </button>
                      </div>
                    )
                  }
                />
              )}
            </div>
          )}
          {data.isCollector && <div hidden={tab !== "已归档"}>
            <KlineArchiveRecords owner={ownerId} revision={data.sourceRevision} active={active && tab==="已归档"}
              filter={archiveFilter} refresh={refresh} onChange={setArchiveFilter}
              name={item=><SecurityName item={item} icons={stockIcons}/>}
              open={item=>{open(item);setMarket(item.market);setSearch(item.code);setTerm(item.code);setPage(1);setTab("证券详情");}} />
          </div>}
        </>
      )}
    </div>
  );
}
