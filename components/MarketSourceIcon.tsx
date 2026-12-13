"use client";

import { useEffect } from "react";
import { IconBrandYahoo } from "@tabler/icons-react";
import { brokerIconUrl } from "@/lib/brokerIcons";
import { pickStockIcon } from "@/lib/stockIconKey";
import { ensureStockIcons, useAssetIcons } from "@/lib/useAssetIcons";
import SafeAssetImage from "./SafeAssetImage";

const sourceStocks = [
  { market: "HK", code: "00700" },
  { market: "US", code: "YHOO" },
];

export function useMarketSourceIcons(active = true): Record<string, string | undefined> {
  const { brokerIcons, stockIcons } = useAssetIcons(["broker", "stock"]);
  useEffect(() => {
    if (active) void ensureStockIcons(sourceStocks);
  }, [active]);
  return {
    futu: brokerIconUrl(brokerIcons, "富途证券") || brokerIconUrl(brokerIcons, "FUTU"),
    eastmoney: brokerIconUrl(brokerIcons, "东方财富") || brokerIconUrl(brokerIcons, "EASTMONEY"),
    tencent: pickStockIcon(stockIcons, "HK", "00700"),
    yahoo: pickStockIcon(stockIcons, "US", "YHOO"),
  };
}

export default function MarketSourceIcon({
  source,
  src,
  className,
}: {
  source: string;
  src?: string;
  className: string;
}) {
  return (
    <span className={className} aria-hidden="true">
      <SafeAssetImage
        src={src}
        className="market-source-image"
        style={{ width: "100%", height: "100%" }}
        showFallbackWhileLoading={false}
        fallback={source === "yahoo" ? <IconBrandYahoo className="market-source-yahoo" size={20} /> : null}
      />
    </span>
  );
}
