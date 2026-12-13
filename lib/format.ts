export function fmtNum(n: number | "", digits = 2) {
  if (n === "" || n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return Number(n).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

const tradePriceFormat = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 8 });

export function fmtTradePrice(price: number | null | undefined) {
  return price != null && Number.isFinite(price) ? tradePriceFormat.format(price) : "—";
}

/** 价格数字按市场取小数位：美股（US）3 位，其余 2 位 */
export function fmtNumMarket(n: number | "", market?: string) {
  return fmtNum(n, market === "US" ? 3 : 2);
}

/** 价格显示统一入口：货币符号 + 数字（无效值返回 —），确保所有价格列都带货币符号；
 *  美股（US）保留 3 位小数，其余市场 2 位。 */
export function fmtPrice(n: number | "", currency: string, market?: string) {
  const v = fmtNum(n, market === "US" ? 3 : 2);
  if (v === "—") return v;
  return currency + v;
}

/** Ledger display only. Stored unit prices can carry more precision than quotes. */
export function fmtLedgerUnitPrice(value: unknown, market: unknown) {
  const original = typeof value === "string" ? value.trim() : value;
  if (typeof original !== "number" && (typeof original !== "string" || !original)) return "—";
  const numeric = Number(original);
  if (!Number.isFinite(numeric)) return "—";
  const digits = market === "HK" ? 3 : market === "US" && Math.abs(numeric) > 0 && Math.abs(numeric) < 1 ? 4 : 2;
  return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits })
    .format((numeric === 0 ? 0 : original) as number | `${number}`);
}

const ledgerAmountFormat = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function fmtLedgerAmount(value: unknown) {
  const decimal = typeof value === "string" ? value.trim() : value;
  if (typeof decimal !== "number" && (typeof decimal !== "string" || !decimal)) return "—";
  const amount = Number(decimal);
  if (!Number.isFinite(amount)) return "—";
  const formatted = ledgerAmountFormat.format(decimal as number | `${number}`);
  return formatted === "-0.00" ? "0.00" : formatted;
}

const ledgerQuantityFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 20 });

export function fmtLedgerQuantity(value: unknown) {
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return "未登记";
  if (!Number.isFinite(Number(value))) return "未登记";
  return ledgerQuantityFormat.format(value as number | `${number}`);
}

export function fmtQty(n: number | "") {
  if (n === "" || n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return Number(n).toLocaleString("zh-CN", { maximumFractionDigits: 4 });
}

export function fmtMoney(n: number, currency: string) {
  if(!Number.isFinite(n))return "—";
  const sign = n < 0 ? "-" : "";
  return sign + currency + Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** 货币金额紧凑显示，避免韩元等高面额货币撑破卡片。 */
export function fmtMoneyCompact(n: number, currency: string): string {
  if (!Number.isFinite(n)) return "—";
  const sign = n < 0 ? "-" : "";
  const value = Math.abs(n);
  const format = (amount: number, unit: string) => `${sign}${currency}${amount.toLocaleString("zh-CN", { minimumFractionDigits: amount < 10 ? 2 : 1, maximumFractionDigits: 2 })}${unit}`;
  if (value >= 1e12) return format(value / 1e12, "万亿");
  if (value >= 1e8) return format(value / 1e8, "亿");
  if (value >= 1e4) return format(value / 1e4, "万");
  return fmtMoney(n, currency);
}

function calendarUnit(value: number, narrow: boolean): string {
  const units = [[1e3, "K"], [1e6, "M"], [1e9, "B"], [1e12, "T"]] as const;
  let index = 0;
  for (let i = 1; i < units.length && value >= units[i][0]; i++) index = i;
  let scaled = value / units[index][0];
  let digits = narrow ? 1 : scaled < 10 ? 2 : scaled < 100 ? 1 : 0;
  if (index < units.length - 1 && Number(scaled.toFixed(digits)) >= 1000) {
    index += 1;
    scaled = value / units[index][0];
    digits = narrow ? 1 : scaled < 10 ? 2 : scaled < 100 ? 1 : 0;
  }
  return `${scaled.toLocaleString("en-US", { maximumFractionDigits: digits })}${units[index][1]}`;
}

/** 收益日历专用美式金额缩写；其他财务视图仍沿用原有的中文单位。 */
export function fmtMoneyCalendarCompact(n: number, currency: string, compactFrom = 1e3): string {
  if (!Number.isFinite(n)) return "—";
  const value = Math.abs(n);
  if (value < compactFrom) return `${n < 0 ? "−" : ""}${fmtMoney(value, currency)}`;
  return `${n < 0 ? "−" : ""}${currency}${calendarUnit(value, false)}`;
}

/** 七列手机日历专用金额：K/M/B/T 缩写并省略小额小数，避免窄格溢出。 */
export function fmtMoneyCalendarCell(n: number, currency: string): string {
  if (!Number.isFinite(n)) return "—";
  const value = Math.abs(n);
  if (value >= 1e3) return `${currency}${calendarUnit(value, true)}`;
  return `${currency}${Math.round(value).toLocaleString("zh-CN")}`;
}

/** 受宽度约束的金额：常规数值保留完整精度，大数强制使用中文金融单位。 */
export function fmtMoneyAdaptive(n: number, currency: string, compactFrom = 1e7): string {
  return Math.abs(n) >= compactFrom ? fmtMoneyCompact(n, currency) : fmtMoney(n, currency);
}

/** 无货币符号的大数紧凑显示，用于分享卡等符号/币种后置场景。 */
export function fmtNumberCompactZh(n: number, compactFrom = 1e7): string {
  if (!Number.isFinite(n)) return "—";
  const sign = n < 0 ? "-" : "";
  const value = Math.abs(n);
  const format = (amount: number, unit: string) => `${sign}${amount.toLocaleString("zh-CN", { minimumFractionDigits: amount < 10 ? 2 : 1, maximumFractionDigits: 2 })}${unit}`;
  if (value >= 1e12) return format(value / 1e12, "万亿");
  if (value >= 1e8) return format(value / 1e8, "亿");
  if (value >= compactFrom) return format(value / 1e4, "万");
  return `${sign}${value.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** 大数简化（市值等）：万亿 / 亿 / 万，如 4.57 万亿、306.17 亿 */
export function fmtCap(n: number): string {
  if (!n || !Number.isFinite(n)) return "—";
  const v = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (v >= 1e12) return `${sign}${(v / 1e12).toFixed(2)} 万亿`;
  if (v >= 1e8) return `${sign}${(v / 1e8).toFixed(2)} 亿`;
  if (v >= 1e4) return `${sign}${(v / 1e4).toFixed(2)} 万`;
  return `${sign}${Math.round(v)}`;
}

export function fmtPct(n: number) {
  if (!Number.isFinite(n)) return "—";
  return (n * 100).toFixed(2) + "%";
}

/** 本地日历日期（YYYY-MM-DD）。禁止用 toISOString() 取「今天」——它按 UTC 算，
 *  东八区 00:00-08:00 会得到昨天，用于日期选择 / 默认日期就会错一天。 */
/**
 * 相对时间（主流社交软件的写法）：刚刚 / N 分钟前 / N 小时前 / 昨天 HH:MM / MM-DD HH:MM。
 * 纯函数，`now` 可注入 —— 只在客户端渲染的地方用（服务端渲染会因为「现在」不同而水合不一致）。
 */
export function formatRelativeTime(value: string, now: number = Date.now()): string {
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return value || "";
  const diff = now - time;
  const minute = 60_000;
  if (diff < minute) return "刚刚";
  if (diff < 60 * minute) return `${Math.floor(diff / minute)} 分钟前`;
  if (diff < 24 * 60 * minute) return `${Math.floor(diff / (60 * minute))} 小时前`;
  const date = new Date(time);
  const clock = `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  const startOfToday = new Date(now);
  startOfToday.setHours(0, 0, 0, 0);
  if (time >= startOfToday.getTime() - 24 * 60 * minute && time < startOfToday.getTime()) return `昨天 ${clock}`;
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, "0")} ${clock}`;
}

export function localDateKey(date: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

export function fmtDateTime(iso: string) {
  const d = new Date(iso);
  return d.toLocaleString("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false
  });
}

/** 统一腾讯行情时间（市场当地时间）：YYYY-MM-DD HH:mm */
export function fmtQuoteTime(raw: string): string {
  if (!raw) return "";
  let m: RegExpMatchArray | null;
  // 2026-07-31 16:00:01
  m = /^(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2})/.exec(raw);
  if (m) return `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
  // ISO：2026-07-31T23:59:52+00:00
  m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(raw);
  if (m) return `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
  // 2026/07/31 16:08:42
  m = /^(\d{4})\/(\d{2})\/(\d{2})\s+(\d{2}):(\d{2})/.exec(raw);
  if (m) return `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
  // 20260731161450
  m = /^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$/.exec(raw);
  if (m) return `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
  return raw;
}
