"use client";

import { useEffect } from "react";
import { usePathname } from "next/navigation";
import SitePixelBackground from "@/components/SitePixelBackground";

export default function SiteBg({ initialBackground }: { initialBackground: string }) {
  const pathname = usePathname();
  useEffect(() => {
    let revision = 0;
    function display(bg: string, current: number) {
      if (current !== revision) return;
      const style = document.documentElement.style;
      if (!bg) { style.setProperty("--site-bg-image", "none"); return; }
      const probe = new Image();
      probe.onload = () => { if (revision === current) style.setProperty("--site-bg-image", `url("${bg}")`); };
      probe.onerror = () => { if (revision === current) style.setProperty("--site-bg-image", "none"); };
      probe.src = bg;
    }
    display(initialBackground, revision);
    function refresh() {
      const current = ++revision;
      fetch("/api/settings/public").then(res => res.ok ? res.json() : null)
        .then(data => { if (data) display(data.settings?.homepageBg || "", current); })
        .catch(() => {});
    }
    window.addEventListener("fire:settings-updated", refresh);
    return () => { ++revision; window.removeEventListener("fire:settings-updated", refresh); };
  }, [initialBackground]);

  return <SitePixelBackground key={pathname} />;
}
