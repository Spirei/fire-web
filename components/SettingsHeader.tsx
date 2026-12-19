"use client";

import { createContext, useContext } from "react";

export const SettingsSectionSelection = createContext<{ active: string; anchors: readonly string[] } | null>(null);

const ICON_PATHS: Record<string, React.ReactNode> = {
  tickets: (<><path d="M4 5h16a1 1 0 0 1 1 1v3a3 3 0 0 0 0 6v3a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-3a3 3 0 0 0 0-6V6a1 1 0 0 1 1-1Z"/><path d="M14 5v2m0 4v2m0 4v2"/></>),
  "kline-archive": (<><path d="M5 3v4m0 9v5M12 4v7m0 7v2M19 2v3m0 8v6"/><rect x="3" y="7" width="4" height="9" rx="1"/><rect x="10" y="11" width="4" height="7" rx="1"/><rect x="17" y="5" width="4" height="8" rx="1"/></>),
  "quote-sources": (<><path d="M3 6h7m4 0h7M3 12h3m4 0h11M3 18h11m4 0h3"/><circle cx="12" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="16" cy="18" r="2"/></>),
  hithink: (<><path d="M12 2.8 19.5 7v10L12 21.2 4.5 17V7Z"/><path d="M8.5 14.5v-3m3.5 3v-5m3.5 5v-2"/></>),
  "backup-recovery": (<><ellipse cx="9" cy="5" rx="6" ry="3"/><path d="M3 5v12c0 1.7 2.7 3 6 3m6-15v7M3 11c0 1.7 2.7 3 6 3"/><path d="M12 18h9m-3-3 3 3-3 3"/></>),
  "profile-home": (<><circle cx="12" cy="12" r="9"/><circle cx="12" cy="9" r="3"/><path d="M5.5 18.3a7 7 0 0 1 13 0"/></>),
  mail: (<><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 6 9 7 9-7"/></>),
  social: (<><circle cx="6" cy="12" r="2"/><circle cx="18" cy="7" r="2"/><circle cx="18" cy="17" r="2"/><path d="M8 11.2 16 8M8 12.8 16 16"/></>),
  wechat: (<><path d="M8 16c-3.2 0-5.5-2-5.5-4.6S4.8 6.8 8 6.8s5.5 2 5.5 4.6c0 .7-.2 1.3-.5 1.9L14 16l-2.4-.8A6 6 0 0 1 8 16Z"/><path d="M14.2 9.2c2 .4 3.5 1.8 3.5 3.5 0 1.3-.8 2.4-2 3.1L17 17.5l-1.4-.6"/></>),
  telegram: (<><path d="m21 4-9 17-3-7-7-3Z"/><path d="m21 4-10 10"/></>),
  feishu: (<><path d="M12 3 4 8.5 12 14l8-5.5Z"/><path d="M4 8.5V16L12 21l8-5V8.5"/><path d="M12 14v7"/></>),
  qq: (<><circle cx="12" cy="12" r="8"/><path d="M8.5 13.2c.8 1.1 2 1.8 3.5 1.8s2.7-.7 3.5-1.8"/><path d="M9 10.5h.01M15 10.5h.01"/></>),
  discord: (<><path d="M8 7.5c2.2-1 5.8-1 8 0"/><path d="m7.5 16 1.2-2.2c-1.6-.6-2.7-1.6-3.2-2.8 2.2 1.2 4.6 1.8 6.5 1.8s4.3-.6 6.5-1.8c-.5 1.2-1.6 2.2-3.2 2.8L16.5 16"/><path d="M9.2 12.2h.01M14.8 12.2h.01"/></>),
  webpush: (<><path d="M6 16V11a6 6 0 0 1 12 0v5"/><path d="M4.5 16h15"/><path d="M10 19a2 2 0 0 0 4 0"/><circle cx="17.5" cy="7.5" r="1.6" fill="currentColor" stroke="none"/></>),
  "mail-templates": (<><path d="M4 3h11l5 5v13H4Z"/><path d="M15 3v5h5M8 12h8M8 16h4"/></>),
  typography: (<><path d="m3 17 4-11 4 11M4.5 13h5M14 10c3-2 6 0 6 3v4m0-4h-3a2 2 0 1 0 3 2M3 21h18"/></>),
  website: (<><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18M6 6.5h.01M9 6.5h.01M6 13h2M6 16h2"/><path d="m15 11 .9 2.1L18 14l-2.1.9L15 17l-.9-2.1L12 14l2.1-.9Z"/></>),
  account: (<><path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6Z"/><path d="m8 12 3 3 5-6"/></>),
  data: (<><path d="M4 4h16v16H4zM4 9h16M9 9v11"/><path d="m13 14 2 2 3-3"/></>),
  "data-management": (<><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6M8 13h8m-8 4h5"/></>),
  password: (<><rect x="3" y="6" width="18" height="12" rx="3"/><path d="M7 11v2m5-2v2m5-2v2"/></>),
  danger: (<><path d="m12 3 10 18H2Z"/><path d="M12 9v5m0 3h.01"/></>),
  badges: (<><rect x="3" y="3" width="7" height="18" rx="2"/><rect x="14" y="3" width="7" height="8" rx="2"/><rect x="14" y="15" width="7" height="6" rx="2"/></>),
  currency: (<><circle cx="12" cy="12" r="9"/><path d="M15 8h-4a2 2 0 0 0 0 4h2a2 2 0 0 1 0 4H9m3-10v12"/></>),
  passkeys: (<><circle cx="8" cy="8" r="4" /><path d="M2 21v-3a6 6 0 0 1 10-4.5M18 15v7m0-3h3" /><circle cx="18" cy="12" r="3" /></>),
  authorizations: (<><rect x="1.5" y="3" width="8" height="18" rx="2.5"/><path d="M5 17h1"/><path d="m18 7 4.5 2v4c0 3-4.5 6-4.5 6s-4.5-3-4.5-6V9Z"/><path d="m15.5 12.5 1.8 1.8 3.2-3.5"/></>),
  "passkey-config": (<><rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 9h6M7 13h3"/><circle cx="17" cy="13" r="2"/><path d="M17 15v3"/></>),
  palette: (<><path d="M12 3a9 9 0 1 0 0 18h1a2 2 0 0 0 1-4c-1-1 0-3 2-3h2a3 3 0 0 0 3-3 9 9 0 0 0-9-8Z" /><circle cx="7" cy="10" r=".7" /><circle cx="11" cy="7" r=".7" /><circle cx="16" cy="8" r=".7" /></>),
  site: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18" />
      <path d="M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18Z" />
    </>
  ),
  sitemanage: (
    <>
      <rect x="3" y="3" width="18" height="18" rx="2.5" />
      <path d="M3 9h18" />
      <path d="M9 21V9" />
    </>
  ),
  stocks: (
    <>
      <path d="M3 3v18h18" />
      <path d="M7 15.5 10 12l3 2.5 4.5-6" />
    </>
  ),
  features: (
    <>
      <rect x="3" y="3" width="7" height="7" rx="2" />
      <rect x="14" y="3" width="7" height="7" rx="2" />
      <rect x="3" y="14" width="7" height="7" rx="2" />
      <path d="M17.5 14v7M14 17.5h7" />
    </>
  ),
  profile: (
    <>
      <circle cx="12" cy="8" r="4" />
      <path d="M4 21v-1.5a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5V21" />
    </>
  ),
  totp: (
    <>
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d="M8 11V8a4 4 0 0 1 8 0v3" />
    </>
  ),
  database: (
    <>
      <ellipse cx="12" cy="5.5" rx="8" ry="3" />
      <path d="M4 5.5v13c0 1.66 3.58 3 8 3s8-1.34 8-3v-13" />
      <path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3" />
    </>
  ),
  api: (
    <>
      <path d="m8 6-6 6 6 6" />
      <path d="m16 6 6 6-6 6" />
      <path d="m13.5 4-3 16" />
    </>
  ),
  cron: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3.5 2" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 8h.01" />
      <path d="M12 12v4" />
    </>
  ),
  about: (
    <>
      <circle cx="12" cy="12" r="8.6" />
      <path d="M12 10.8v4.8" />
      <path d="M12 7.6h.01" />
    </>
  ),
  image: (
    <>
      <rect x="3" y="4" width="18" height="16" rx="2.5" />
      <circle cx="9" cy="10" r="1.8" />
      <path d="m4 18 5-5 3.5 3.5L17 12l3 3" />
    </>
  ),
  list: (
    <>
      <path d="M8 6h13" /><path d="M8 12h13" /><path d="M8 18h13" />
      <circle cx="3.5" cy="6" r="1" fill="currentColor" stroke="none" />
      <circle cx="3.5" cy="12" r="1" fill="currentColor" stroke="none" />
      <circle cx="3.5" cy="18" r="1" fill="currentColor" stroke="none" />
    </>
  ),
  "app-nav": (<><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></>),
  "feedback": (<><path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-9l-5 4v-4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z"/><path d="M8 9h8m-8 4h5"/></>),
  "mobile-nav": (<><rect x="6" y="2" width="12" height="20" rx="3"/><path d="M9 17h6M10 7l2-2 2 2M10 11l2 2 2-2"/></>),
  tag: (
    <>
      <path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8Z" />
      <circle cx="7.5" cy="7.5" r="1" fill="currentColor" stroke="none" />
    </>
  ),
  plug: (
    <>
      <path d="M9 3v6" /><path d="M15 3v6" />
      <path d="M5 9h14v3a7 7 0 0 1-7 7h0a7 7 0 0 1-7-7Z" />
      <path d="M12 19v3" />
    </>
  ),
  "source-reports": (<><path d="M6 3h9l4 4v14H6Z"/><path d="M15 3v5h5M9 12h7M9 16h5"/></>),
  "source-content": (<><path d="M4 5h16v11H9l-5 4Z"/><path d="M8 9h8M8 12h5"/></>),
  trading: (<><path d="M7 7H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h12"/><rect x="7" y="3" width="14" height="18" rx="2.5"/><path d="M11 7h6M11 11h6M11 15h3"/></>),
  "order-cancel": (<><path d="M5 3h10l4 4v6M5 3v18h7M14 3v5h5M9 12h3"/><path d="m15 16 6 6m0-6-6 6"/></>),
  backups: (<><path d="M4 7a8 8 0 1 1-1 8"/><path d="M4 3v4H8M12 8v5l3 2"/></>),
  "delete-account": (<><circle cx="9" cy="8" r="4"/><path d="M3 21v-2a6 6 0 0 1 10-5.5M17 14l5 5m0-5-5 5"/></>),
  key: (
    <>
      <circle cx="8" cy="15" r="4" />
      <path d="m11 12 9-9" /><path d="M17 6l3 3" /><path d="M14 9l2 2" />
    </>
  ),
  home: (
    <>
      <path d="m3 11 9-7 9 7" />
      <path d="M5 9.5V21h14V9.5" />
      <path d="M10 21v-6h4v6" />
    </>
  ),
  pen: (
    <>
      <path d="M12 20h9" />
      <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
    </>
  ),
  trade: (
    <>
      <path d="M3 17 9 11l3.5 3L20 7" />
      <path d="M15 7h5v5" />
      <path d="M3 21h18" />
    </>
  ),
  model: (
    <>
      <path d="M12 3.2 14.1 8l4.7 2.1-4.7 2.1L12 17l-2.1-4.8-4.7-2.1L9.9 8Z" />
      <path d="M18.3 15.2 19.2 17l1.8.8-1.8.8-.9 1.9-.8-1.9-1.9-.8 1.9-.8Z" />
    </>
  )
};

export function SubNavIcon({ name, className = "h-[17px] w-[17px]", size }: { name: string; className?: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      {ICON_PATHS[name] || ICON_PATHS.site}
    </svg>
  );
}

export default function SettingsHeader({
  name,
  title,
  desc,
  action,
  hideIcon = false
}: {
  name: string;
  title: string;
  desc?: React.ReactNode;
  action?: React.ReactNode;
  hideIcon?: boolean;
}) {
  return (
    <div className="settings-section-heading flex items-center gap-3">
      {!hideIcon && (
        <span className="settings-heading-icon flex h-10 w-10 flex-none items-center justify-center rounded-xl border border-edge text-muted">
          <SubNavIcon name={name} className="h-5 w-5" />
        </span>
      )}
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <h3 className="text-base font-bold">{title}</h3>
          {action}
        </div>
        {desc && <p className="mt-0.5 text-xs text-muted">{desc}</p>}
      </div>
    </div>
  );
}

export function SettingsSection({
  icon,
  title,
  desc,
  children,
  action,
  titleAction,
  className,
  id
}: {
  icon: string;
  title: string;
  desc?: React.ReactNode;
  children: React.ReactNode;
  action?: React.ReactNode;
  titleAction?: React.ReactNode;
  className?: string;
  id?: string;
}) {
  const selection = useContext(SettingsSectionSelection);
  return (
    <section id={id} hidden={Boolean(id && selection?.anchors.includes(id) && selection.active !== id)} className={`settings-section-card ${className || ""}`}>
      <div className="settings-section-top flex items-start justify-between gap-4" data-has-description={Boolean(desc)}>
        <div className="flex min-w-0 items-start gap-3.5">
          <span className="settings-section-icon flex h-8 w-8 flex-none items-center justify-center rounded-md">
            <SubNavIcon name={icon} className="h-4 w-4" />
          </span>
          <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <h4 className="leading-tight">{title}</h4>
              {titleAction && <span className="settings-section-title-action inline-flex" onClick={(e) => e.stopPropagation()}>{titleAction}</span>}
            </div>
            {desc && <p className="max-w-3xl leading-6">{desc}</p>}
          </div>
        </div>
        <div className="flex flex-none items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
          {action && <span className="settings-section-primary-actions inline-flex items-center gap-1.5">{action}</span>}
        </div>
      </div>
      <div className="settings-section-body">{children}</div>
    </section>
  );
}
