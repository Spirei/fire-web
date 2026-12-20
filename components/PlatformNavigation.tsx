"use client";

import { TicketBadge } from "./TicketQueue";

import type { ReactNode } from "react";
import { IconWallet, IconNews, IconPhoto, IconDatabase, IconFolder, IconAdjustmentsHorizontal, IconPalette, IconChevronRight } from "@tabler/icons-react";
import { usePersistedState } from "@/lib/usePersistedState";
import { preloadView } from "@/lib/viewPreload";
import { WORKSPACE_CATEGORIES } from "@/lib/workspaceNavigation";

type Item = { key: string; label: string; icon: ReactNode };
const categoryIcons = {
  investment: IconWallet,
  feed: IconNews,
  resources: IconPhoto,
  data: IconDatabase,
  management: IconFolder,
  system: IconAdjustmentsHorizontal,
};


export default function PlatformNavigation({ items, activeKey, onSelect, onSettings, onDrop, onDragStart, onDragEnd, onPrepare }: {
  items: Item[]; activeKey: string; onSelect: (key: string) => void; onSettings: (sub: string) => void;
  onDrop: (key: string) => void; onDragStart: (key: string) => void; onDragEnd: () => void;
  onPrepare?: (key: string) => void;
}) {
  const [expanded, setExpanded] = usePersistedState<Record<string, boolean>>("fire:platform-navigation-expanded", {});
  return <div className="platform-navigation">{WORKSPACE_CATEGORIES.map(group => {
    const children = items.filter(item => group.keys.some(key => key === item.key));
    if (!children.length) return null;
    const CategoryIcon = categoryIcons[group.key];
    const current = children.some(item => item.key === activeKey);
    const open = expanded?.[group.key] ?? current;
    return <section key={group.key}>
      <button type="button" className={current ? "platform-group is-current" : "platform-group"} aria-label={group.label} aria-expanded={open} aria-controls={`platform-group-${group.key}`} onClick={() => setExpanded(previous => ({ ...previous, [group.key]: !open }))}>
        <CategoryIcon size={21} stroke={1.5} /><span>{group.label}</span>{group.key === "management" && !open && children.some(item => item.key === "tickets") && <TicketBadge />}<IconChevronRight className={open ? "is-expanded" : ""} size={17} stroke={1.6} />
      </button>
      <div id={`platform-group-${group.key}`} hidden={!open} className="platform-group-children">
        {children.map(item => <button type="button" key={item.key} className={`fire-sidebar-item platform-child ${activeKey === item.key ? "fire-sidebar-item-active" : ""}`} aria-label={item.label} aria-current={activeKey === item.key ? "page" : undefined} onClick={() => onSelect(item.key)} onPointerEnter={event => { if (event.pointerType === "mouse") { preloadView(item.key); onPrepare?.(item.key); } }} onFocus={() => { preloadView(item.key); onPrepare?.(item.key); }} draggable onDragStart={event => { event.stopPropagation(); event.dataTransfer.effectAllowed="move"; event.dataTransfer.setData("text/plain", item.key); onDragStart(item.key); }} onDragOver={event => event.preventDefault()} onDrop={event => { event.preventDefault(); event.stopPropagation(); onDrop(item.key); }} onDragEnd={onDragEnd}>
          {item.icon}<span className="fire-sidebar-label truncate">{item.label}</span>{item.key === "tickets" && <TicketBadge />}
        </button>)}

      </div>
    </section>;
  })}</div>;
}
PlatformNavigation.AppearanceIcon = function AppearanceIcon() { return <IconPalette size={23} stroke={1.5} />; };
