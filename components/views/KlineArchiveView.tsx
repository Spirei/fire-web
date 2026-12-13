"use client";

import PrivateKlineArchive from "@/components/PrivateKlineArchive";
import { useWorkspaceActive } from "@/lib/workspacePanel";
import { KLINE_ARCHIVE_TAB } from "@/lib/workspaceRouting";

export default function KlineArchiveView({ ownerId }: { ownerId: string }) {
  const active = useWorkspaceActive();
  return (
    <section className="mx-auto w-full min-w-0 max-w-[1280px]" aria-labelledby="kline-archive-title">
      <h1 id="kline-archive-title" className="mb-5 text-2xl font-semibold text-ink">
        {KLINE_ARCHIVE_TAB.label}
      </h1>
      <PrivateKlineArchive key={ownerId} ownerId={ownerId} active={active} />
    </section>
  );
}
