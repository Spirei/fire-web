"use client";

import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { IconCalendar, IconChevronLeft, IconChevronRight, IconWorld } from "@tabler/icons-react";
import AppSelect from "@/components/AppSelect";
import { IconButton } from "@/components/Capsule";
import MarketIcon from "@/components/MarketIcon";
import MarketSourceIcon, { useMarketSourceIcons } from "@/components/MarketSourceIcon";
import { ensureStockIcons } from "@/lib/useAssetIcons";
import { accountReadHeaders } from "@/lib/privateReadContext";
import { platformRequest, PlatformRequestError } from "@/lib/platformRequest";
import { selectPopoverPlacement } from "@/lib/selectPopover";
import s from "./PrivateKlineArchive.module.css";

type ArchiveRecord = {
  market: string; code: string; name?: string; collected_at: string;
  days: number; weeks: number | null; months: number | null; years: number | null;
};
export type CatalogueItem = {
  market: string; code: string; name?: string;
  day_count?: number; last_day?: string | null; identity_conflict?: boolean;
};
export type ArchivePage<T> = {
  owner: string; sourceRevision: string | null; items: T[]; total: number; page: number; pages: number;
  dates: string[]; source: string | null;
};
export type ArchiveFilter = { market: string; day: string; page: number };
const pageCacheLifetime = 20000;
const archiveZone = "Asia/Shanghai";
const localDay = (value: Date) => new Intl.DateTimeFormat("sv-SE", {
  timeZone: archiveZone, year:"numeric", month:"2-digit", day:"2-digit",
}).format(value);
const localTime = (value: Date) => new Intl.DateTimeFormat("zh-CN", {
  timeZone: archiveZone, hour:"2-digit", minute:"2-digit", hourCycle:"h23",
}).format(value);
const pad = (v: number) => String(v).padStart(2,"0");
const num = (v: number) => v.toLocaleString("zh-CN");

export function useKlinePage<T>(active: boolean, owner: string, revision: string | null | undefined, query: string, refresh: number, delay = 0) {
  const key = JSON.stringify([owner, revision, query, refresh]);
  const cache = useRef(new Map<string, { value: ArchivePage<T>; time: number }>());
  const [last, setLast] = useState<{ key: string; value: ArchivePage<T> }>();
  const [failure, setFailure] = useState<{ key: string; error: string }>();
  useEffect(() => {
    if (!active || !revision) return;
    const saved = cache.current.get(key);
    if (saved && Date.now() - saved.time < pageCacheLifetime) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void platformRequest<ArchivePage<T>>("/api/fire/kline-archive?" + query, {
        headers: accountReadHeaders(owner), signal: controller.signal,
      }).then(value => {
        if (controller.signal.aborted) return;
        if (value.owner !== owner || value.sourceRevision !== revision) {
          cache.current.clear();
          setLast(undefined);
          setFailure({key,error:"行情来源或账号已变化，请刷新"});
          return;
        }
        if (cache.current.size >= 12) cache.current.delete(cache.current.keys().next().value!);
        cache.current.set(key,{value,time:Date.now()});
        setLast({key,value});
        setFailure(undefined);
      }).catch(error => {
        if (controller.signal.aborted) return;
        if (error instanceof PlatformRequestError && [401,403].includes(error.status ?? 0)) {
          cache.current.clear();
          setLast(undefined);
        }
        setFailure({key,error:error instanceof Error ? error.message : "读取失败"});
      });
    },delay);
    return () => { window.clearTimeout(timer); controller.abort(); };
  },[active,owner,revision,query,refresh,key,delay]);
  const cached = cache.current.get(key)?.value;
  const previous = last?.value.owner === owner && last?.value.sourceRevision === revision ? last.value : undefined;
  const error = failure?.key === key ? failure.error : "";
  return { data: cached ?? previous, ready: !!cached && !error, error };
}

export function KlineMarketSelect({ value, onChange, label }: { value: string; onChange: (market: string) => void; label: string }) {
  return <AppSelect ariaLabel={label} className={s.marketFilter} value={value} onChange={onChange} options={[
    {value:"",label:"全部市场",icon:<IconWorld size={16} aria-hidden="true" />},
    ...Object.entries({US:"美股",HK:"港股",CN:"A 股"}).map(([value,label])=>({value,label,icon:<MarketIcon size={16} market={value} />})),
  ]} />;
}

export function KlinePager({ page, pages, label, total, busy, onChange }: {
  page: number; pages: number; label: string; total?: number; busy?: boolean; onChange: (page: number) => void;
}) {
  if (total == null && pages <= 1) return null;
  return <nav aria-label={label} className={s.pager}>
    {total != null && <small>{num(total)} 只</small>}
    {pages > 1 && <div className={s.pagerPill}>
      <IconButton label="上一页" size="sm" disabled={busy || page <= 1} onClick={() => onChange(page-1)}><IconChevronLeft size={15}/></IconButton>
      <small aria-label={"第 " + page + " 页，共 " + pages + " 页"}><b>{num(page)}</b> / {num(pages)}</small>
      <IconButton label="下一页" size="sm" disabled={busy || page >= pages} onClick={() => onChange(page+1)}><IconChevronRight size={15}/></IconButton>
    </div>}
  </nav>;
}

function calendarPlacement(trigger: HTMLButtonElement | null) {
  const box = trigger?.getBoundingClientRect();
  if (!box) return null;
  const width = Math.min(292,window.innerWidth-24);
  return selectPopoverPlacement({top:box.top,bottom:box.bottom,left:box.right-width,width},
    {width,height:300},{left:0,top:0,width:window.innerWidth,height:window.innerHeight});
}

function ArchiveCalendar({ owner, revision, active, market, day, refresh, onChange }: {
  owner: string; revision: string | null; active: boolean; market: string; day: string; refresh: number;
  onChange: (day: string) => void;
}) {
  const [position,setPosition] = useState<{top:number;left:number;width:number;maxHeight:number}|null>(null);
  const open = active && position !== null;
  const [month,setMonth] = useState("");
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  const currentMonth = localDay(new Date()).slice(0,7);
  const calendar = useKlinePage(open, owner, revision, new URLSearchParams({view:"calendar",market,month}).toString(), refresh);
  const [year,mon] = (month || currentMonth).split("-").map(Number);
  const first = (new Date(Date.UTC(year,mon-1,1)).getUTCDay()+6)%7;
  const dayCount = new Date(Date.UTC(year,mon,0)).getUTCDate();
  const shift = (n: number) => setMonth(new Date(Date.UTC(year,mon-1+n,1)).toISOString().slice(0,7));
  const available = new Set(calendar.ready ? calendar.data?.dates : []);
  useEffect(()=>{if(!active) setPosition(null);},[active]);
  useEffect(() => {
    if (!open) return;
    panel.current?.focus({preventScroll:true});
    const dismiss = (event: PointerEvent) => {
      if (event.target instanceof Node && !trigger.current?.contains(event.target) && !panel.current?.contains(event.target)) setPosition(null);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setPosition(null); trigger.current?.focus();
    };
    const reposition = (event: Event) => {
      if (event.target instanceof Node && panel.current?.contains(event.target)) return;
      const next = calendarPlacement(trigger.current);
      setPosition(current => {
        if (!current || !next) return null;
        return current.top === next.top && current.left === next.left &&
          current.width === next.width && current.maxHeight === next.maxHeight ? current : next;
      });
    };
    document.addEventListener("pointerdown",dismiss);
    document.addEventListener("keydown",escape);
    window.addEventListener("resize",reposition);
    window.addEventListener("scroll",reposition,true);
    return () => {
      document.removeEventListener("pointerdown",dismiss);
      document.removeEventListener("keydown",escape);
      window.removeEventListener("resize",reposition);
      window.removeEventListener("scroll",reposition,true);
    };
  },[open]);
  return <>
    <IconButton framed ref={trigger} label="选择归档日期" aria-haspopup="dialog" aria-expanded={!!position}
      aria-controls={position ? id : undefined} onClick={() => {
        if (position) {setPosition(null);return;}
        setMonth(day ? day.slice(0,7) : currentMonth);
        setPosition(calendarPlacement(trigger.current));
      }}><IconCalendar size={17}/></IconButton>
    {active && position && createPortal(<div id={id} ref={panel} role="dialog" tabIndex={-1} aria-label="归档日历" className={s.calendar} style={position}>
      <div className={s.calendarHead}>
        <IconButton label="上个月" onClick={()=>shift(-1)}><IconChevronLeft size={16}/></IconButton>
        <b>{year} 年 {mon} 月</b>
        <IconButton label="下个月" disabled={month >= currentMonth} onClick={()=>shift(1)}><IconChevronRight size={16}/></IconButton>
      </div>
      {calendar.error && <p role="alert">{calendar.error}</p>}
      <div className={s.calendarGrid}>
        {["一","二","三","四","五","六","日"].map(name=><small key={name}>{name}</small>)}
        {Array.from({length:42},(_,index)=>{
          const n=index-first+1;
          if (n < 1 || n > dayCount) return <span key={index}/>;
          const date=month+"-"+pad(n);
          return <button type="button" key={index} aria-label={date} aria-pressed={date===day}
            data-archived={available.has(date) || undefined} disabled={!available.has(date) && day!==date}
            onClick={()=>{onChange(date===day ? "" : date);setPosition(null);trigger.current?.focus();}}>{n}</button>;
        })}
      </div>
    </div>,document.body)}
  </>;
}

export function KlineArchiveRecords({ owner, revision, active, filter, refresh, onChange, name, open }: {
  owner: string; revision: string | null; active: boolean; filter: ArchiveFilter; refresh: number;
  onChange: (filter: ArchiveFilter) => void; name: (item: CatalogueItem) => React.ReactNode; open: (item: CatalogueItem) => void;
}) {
  const query = new URLSearchParams({view:"archived", market:filter.market, day:filter.day, page:String(filter.page)}).toString();
  const result=useKlinePage<ArchiveRecord>(active,owner,revision,query,refresh);
  const sources=useMarketSourceIcons(active);
  const items=result.data?.items;
  useEffect(()=>{if(active && items?.length) void ensureStockIcons(items);},[active,items]);
  return <section className={s.panel} aria-label="已归档证券">
    <div className={s.archiveHead}>
      <strong>{filter.day || "全部日期"}</strong>
      <KlineMarketSelect label="按归档市场筛选" value={filter.market} onChange={market=>onChange({...filter,market,page:1})} />
      <span className={s.archiveActions}>
        {result.data && <small>{num(result.data.total)} 只已归档</small>}
        <ArchiveCalendar owner={owner} revision={revision} active={active} day={filter.day} market={filter.market} refresh={refresh}
          onChange={day=>onChange({...filter,day,page:1})}/>
      </span>
    </div>
    <div className={s.archiveColumns} aria-hidden="true">
      <span>证券</span><span className={s.archiveCounts}>{["日 K","周 K","月 K","年 K"].map(p=><small key={p}>{p}</small>)}</span>
      <span>完成时间</span><span>行情源</span>
    </div>
    {result.error && <p role="alert">{result.error}</p>}
    {result.ready && !result.data?.total && <small>暂无归档记录</small>}
    <ul className={s.archiveRows} aria-label="归档明细" aria-busy={!result.ready && !result.error}>
      {items?.map(item=>{
        const date=new Date(item.collected_at);
        const counts=[item.days,item.weeks,item.months,item.years];
        return <li key={item.market+"."+item.code}>
          <button type="button" onClick={()=>open(item)}>
            <span className={s.archiveName}>{name(item)}</span>
            <span className={s.archiveCounts}>{counts.map((count,i)=><span key={i}>
              <span className={s.archivePeriod}>{["日 K","周 K","月 K","年 K"][i]} </span>{count == null ? "—" : num(count)}
            </span>)}</span>
            <time dateTime={item.collected_at}>{!filter.day && <small>{localDay(date)}</small>}{localTime(date)}</time>
            <span className={s.archiveProvider}>
              {result.data?.source && <MarketSourceIcon source={result.data.source} src={sources[result.data.source]} className={s.providerIcon}/>}
              {result.data?.source === "futu" ? "富途" : result.data?.source || "—"}
            </span>
          </button>
        </li>;
      })}
    </ul>
    {result.data && <KlinePager {...result.data} label="已归档分页" busy={!result.ready}
      onChange={page=>onChange({...filter,page})}/>}
  </section>;
}
