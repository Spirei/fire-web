"use client";

import { fmtLedgerUnitPrice } from "@/lib/format";
import { IconArrowsExchange, IconCalendarStats, IconChevronRight, IconRefresh } from "@tabler/icons-react";
import { useEffect, type ReactNode, type Ref } from "react";
import { IconButton } from "@/components/Capsule";
import EtfDoubleBadge from "@/components/EtfDoubleBadge";
import SafeAssetImage from "@/components/SafeAssetImage";
import { ensureStockIcons, useAssetIcons } from "@/lib/useAssetIcons";
import styles from "./OrderReadView.module.css";

type Data = Record<string, unknown>;
export type LedgerRow = { type: string; id: string; at: string; data: Data };
export type DailyRow = { day: string; revision: number; state: string; pnl: string | null; currency: string; equity?: string | null };
export type RecordQueryFolder = "daily" | "positions" | "funds";
type Display = (value: unknown) => string;

const columns = {
  daily: ["日期", "日终盈亏", "日终净值", "版本/状态"],
  positions: ["名称/代码", "数量", "单位成本", "更新日期"],
  funds: ["流水类型", "原币金额", "记录日期"],
};

export function isVisualLedger(type: string) {
  return type === "position" || type === "cash" || type === "nativeCash";
}

const text = (value: unknown) => typeof value === "string" ? value : "";
const datePart = (value: unknown) => text(value).slice(0, 10) || "—";
const cashEventKind = (kind: unknown) => kind === "trade" ? "交易资金变动" : kind === "registered_void" ? "迁入成交核销" : "App 资金变动";

function nativeCashChanges(data: Data): Data[] {
  const event = data.event as { cash?: unknown } | null;
  return Array.isArray(event?.cash) ? event.cash.filter((change): change is Data => !!change && typeof change === "object") : [];
}

export function investmentRecordTitle(type: string, data: Data, display: Display) {
  if (type === "position") return text(data.name) || "持仓";
  if (type === "cash") return data.kind ? display(data.kind) : "资金分录";
  return cashEventKind((data.event as { kind?: unknown } | null)?.kind);
}

const moneyFormat = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function MoneyAmount({ value, currency, signed }: { value: unknown; currency?: unknown; signed?: boolean }) {
  const decimal = typeof value === "string" ? value.trim() : value;
  if (typeof decimal !== "number" && (typeof decimal !== "string" || !decimal)) return <span>—</span>;
  const amount = Number(decimal);
  if (!Number.isFinite(amount)) return <span>—</span>;

  const prefix = signed && amount > 0 ? "+" : "";
  const label = amount !== 0 && Math.abs(amount) < 0.01
    ? `${amount < 0 ? "−" : prefix}<0.01`
    : `${prefix}${moneyFormat.format(amount === 0 ? 0 : decimal as number | `${number}`)}`;
  const tone = signed ? (amount > 0 ? styles.orderBuy : amount < 0 ? styles.orderSell : undefined) : undefined;
  return <span className={tone}>{label}{typeof currency === "string" && currency && <small>{currency}</small>}</span>;
}

function PositionIdentity({ data, icon, display }: { data: Data; icon?: string; display: Display }) {
  const name = investmentRecordTitle("position", data, display);
  const code = text(data.code), market = text(data.market);
  return <span className={styles.orderQueryIdentity}>
    <span className="relative flex-none">
      <SafeAssetImage src={icon} className="h-6 w-6 rounded-full object-cover"
        fallback={<span className={styles.orderQueryIcon}>{name.slice(0, 1)}</span>} />
      {market && code && <EtfDoubleBadge market={market} code={code} name={name} className="!-bottom-1 !h-3.5 !w-3.5 !text-[7px]" />}
    </span>
    <span className="min-w-0"><strong className={styles.orderQueryName} title={name}>{name}</strong>
      <small><span className={styles.orderMarket}>{market}</span> {code}</small>
    </span>
  </span>;
}

export default function InvestmentRecordQuery({ ref, folder, label, rows, loading, controls, footer, state, display, onRefresh, onOpen }: {
  ref?: Ref<HTMLElement>;
  folder: RecordQueryFolder; label: string; rows: (LedgerRow | DailyRow)[]; loading: boolean;
  controls?: ReactNode; footer?: ReactNode; state?: ReactNode; display: Display;
  onRefresh: () => void; onOpen: (row: LedgerRow | DailyRow, trigger: HTMLButtonElement) => void;
}) {
  const { stockIcons } = useAssetIcons(folder === "positions" ? ["stock"] : []);
  useEffect(() => {
    if (folder !== "positions") return;
    void ensureStockIcons(rows.flatMap(row => "data" in row && row.data.market && row.data.code
      ? [{ market: text(row.data.market), code: text(row.data.code) }] : []));
  }, [folder, rows]);

  return <section ref={ref} tabIndex={-1} className={`${styles.archivedOrders} ${styles.recordQuery}`} aria-label={label} aria-busy={loading || undefined}>
    <div className={styles.recordQueryToolbar}>
      {controls}
      <IconButton size="sm" label={`刷新${label}`} className={styles.orderQueryRefresh} disabled={loading} onClick={onRefresh}>
        <IconRefresh size={16} aria-hidden="true" />
      </IconButton>
    </div>
    {rows.length > 0 && <div className={styles.recordQueryList} data-folder={folder}>
      <div className={styles.recordQueryColumns} aria-hidden="true"><span>{columns[folder][0]}</span>
        {columns[folder].slice(1).map(column => <span key={column}>{column}</span>)}<span />
      </div>
      {rows.map(row => {
        let cells: ReactNode;
        const daily = "day" in row;
        const title = daily ? row.day : investmentRecordTitle(row.type, row.data, display);
        if (daily) {
          cells = <>
            <span className={styles.orderQueryIdentity}><IconCalendarStats size={19} aria-hidden="true" />
              <time dateTime={row.day}>{row.day}</time></span>
            <MoneyAmount value={row.pnl} currency={row.currency} signed />
            <MoneyAmount value={row.equity} currency={row.currency} />
            <span>第 {row.revision} 版<small>{display(row.state)}</small></span>
          </>;
        } else if (folder === "positions") {
          const { data } = row;
          cells = <>
            <PositionIdentity data={data} display={display} icon={stockIcons[`${text(data.market).toUpperCase()}:${text(data.code).toUpperCase()}`]} />
            <span>{display(data.qty)}</span>
            <span>{fmtLedgerUnitPrice(data.cost, data.market)}</span>
            <span><time dateTime={row.at}>{datePart(row.at)}</time>{!!data.deleted_at && <small>已归档移除</small>}</span>
          </>;
        } else {
          const changes = nativeCashChanges(row.data);
          const native = row.type === "nativeCash";
          const currencies = [...new Set(changes.map(change => text(change.currency)).filter(Boolean))];
          cells = <>
            <span className={styles.orderQueryIdentity}><IconArrowsExchange size={19} aria-hidden="true" />
              <span><strong className={styles.orderQueryName}>{title}</strong><small>{native ? "App 原生账本" : "资金分录"}</small></span></span>
            {native ? <span>{changes.length ? `${changes.length} 项余额变动` : "—"}{!!currencies.length && <small>{currencies.join(" · ")}</small>}</span>
              : <MoneyAmount value={row.data.amount} currency={row.data.currency} signed />}
            <time dateTime={row.at}>{datePart(row.at)}</time>
          </>;
        }
        return <button key={daily ? row.day : `${row.type}:${row.id}`} type="button" className={`${styles.queryRow} ${styles.recordQueryRow}`}
          aria-controls="investment-file-preview" onClick={event => onOpen(row, event.currentTarget)}>
          {cells}<IconChevronRight size={14} aria-hidden="true" />
        </button>;
      })}
    </div>}
    {state}
    {footer}
  </section>;
}

export function InvestmentLedgerSummary({ type, data, display }: { type: string; data: Data; display: Display }) {
  const fields: [string, unknown][] = type === "position" ? [
    ["证券代码", data.code], ["市场", data.market], ["数量", data.qty], ["单位成本", data.cost],
    ["更新时间", data.updated_at], ["券商账户", data.broker_account_id],
    ...(data.deleted_at ? [["移除时间", data.deleted_at] as [string, unknown]] : []),
  ] : type === "cash" ? [
    ["流水类型", data.kind], ["原币金额", data.amount], ["币种", data.currency],
    ["发生时间", data.occurred_at], ["券商账户", data.account_id], ["备注", data.note],
  ] : [["流水类型", investmentRecordTitle(type, data, display)], ["账本版本", data.revision], ["登记时间", data.created_at]];
  const changes = nativeCashChanges(data);
  return <div className={`${styles.archivedOrders} ${styles.ledgerSummary}`}>
    <dl>{fields.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{type === "position" && label === "单位成本" ? fmtLedgerUnitPrice(value, data.market) : display(value)}</dd></div>)}</dl>
    {type === "nativeCash" && changes.length > 0 && <table aria-label="原币余额变动">
      <thead><tr><th scope="col">币种/账户</th><th scope="col">变动前</th><th scope="col">变动后</th></tr></thead>
      <tbody>{changes.map((change, index) => <tr key={index}>
        <th scope="row">{display(change.currency)}<small>{change.brokerAccountId ? display(change.brokerAccountId) : "全局现金"}</small></th>
        <td>{display(change.balanceBefore)}</td><td>{display(change.balanceAfter)}</td>
      </tr>)}</tbody>
    </table>}
  </div>;
}
