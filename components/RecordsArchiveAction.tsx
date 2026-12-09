"use client";

import { useEffect, useRef, useState } from "react";
import { IconBriefcase } from "@tabler/icons-react";
import { Capsule } from "@/components/Capsule";
import { InvestmentArchiveAction } from "@/components/InvestmentDataManager";
import { accountReadHeaders } from "@/lib/privateReadContext";
import { useWorkspaceForeground } from "@/lib/useWorkspaceForeground";

async function read(owner: string, countOnly: boolean, signal: AbortSignal) {
  const response = await fetch(countOnly ? "/api/records?countOnly=1" : "/api/records", {
    headers: accountReadHeaders(owner), cache: "no-store", signal,
  });
  if (!response.ok || response.headers.get("X-Alcor-Account-Id") !== owner) throw new Error("未能读取当前账户记录");
  return response.json();
}

export function RecordsArchiveAction({ownerId}: {ownerId: string}) {
  const foreground = useWorkspaceForeground();
  const [count, setCount] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const download = useRef<AbortController | null>(null);
  useEffect(() => {
    if (!foreground) return;
    let current: AbortController;
    function refresh() {
      current?.abort();
      const request = new AbortController();
      current = request;
      void read(ownerId, true, request.signal).then(data => {
        if (!request.signal.aborted) setCount(Number.isSafeInteger(data.count) ? data.count : null);
      }).catch(() => { if (!request.signal.aborted) setCount(null); });
    }
    setBusy(false);
    refresh();
    window.addEventListener("fire:records-updated",refresh);
    return () => {
      current?.abort();download.current?.abort();download.current=null;
      window.removeEventListener("fire:records-updated",refresh);
    };
  }, [foreground,ownerId]);

  async function exportRows() {
    if (download.current) return;
    const request = new AbortController();
    download.current = request;
    setBusy(true);setError("");
    try {
      const rows = await read(ownerId,false,request.signal);
      if (request.signal.aborted) return;
      if (!Array.isArray(rows)) throw new Error("记录格式无效");
      const stamp = new Date();
      const day = [stamp.getFullYear(), String(stamp.getMonth()+1).padStart(2,"0"), String(stamp.getDate()).padStart(2,"0")].join("");
      const url = URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:"application/json"}));
      const link = document.createElement("a");
      link.href=url;link.download=`alcor-backup-${day}.json`;link.click();
      setTimeout(()=>URL.revokeObjectURL(url),0);
      setCount(rows.length);
    } catch (cause) {
      if (!request.signal.aborted) setError(cause instanceof Error ? cause.message : "导出失败，请重试");
    } finally {
      if (download.current===request) { download.current=null;setBusy(false); }
    }
  }
  return <InvestmentArchiveAction icon={<IconBriefcase size={18} />} title="持仓与自选" description={error || (count === null ? undefined : `共 ${count} 条记录。`)}>
    <Capsule variant="secondary" size="sm" type="button" busy={busy} onClick={exportRows}>导出</Capsule>
  </InvestmentArchiveAction>;
}
