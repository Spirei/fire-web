"use client";

import { useEffect, useRef, useState } from "react";

type Summary = { id: number; kind: "issue" | "idea"; status: "open" | "answered" | "resolved"; summary: string; updated: number; revision: number };
type Thread = Summary & {
  messages: {id:number; support:boolean; text:string; created:number}[];
  device: Record<string,string> | null;
  media: {id:number; extension:string}[];
};
type Page = { items: Summary[]; next: number | null };
const statuses = { open: "待处理", answered: "已回复", resolved: "已解决" };
const labels:Record<string,string> = { name:"设备", model:"型号", system:"系统", os:"系统版本", version:"应用版本", build:"构建", power:"电池状态", battery:"电量", memory:"内存", disk:"可用空间" };
const date = (seconds:number) => new Date(seconds * 1000).toLocaleString("zh-CN");
const base = "/api/admin/feedback";
const button = "rounded-lg border border-edge-strong px-3 py-2 text-sm hover:bg-bg-gray disabled:opacity-50";

export default function FeedbackInbox({account}:{account:string}) {
  const [page,setPage] = useState<Page>();
  const [thread,setThread] = useState<Thread>();
  const drafts = useRef(new Map<number,string>());
  const [draft,setDraft] = useState("");
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    load();
  }, []);
  const [resolve,setResolve] = useState(false);
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const pending = useRef<{body:string;id:string} | null>(null);
  const headers = {"X-Alcor-Expected-Account":account};
  async function perform(action:()=>Promise<void>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await action(); }
    catch (e) { setError(e instanceof Error ? e.message : "读取失败，请重试"); }
    finally { setBusy(false); }
  }
  async function request<T>(suffix:string, body?:string):Promise<T> {
    const res = await fetch(base+suffix,{method:body?"POST":"GET",headers:{...headers,"Content-Type":"application/json"},body,cache:"no-store",signal:AbortSignal.timeout(20000)});
    const value = await res.json();
    if (!res.ok) throw new Error(value.error || value.detail || ("请求失败 HTTP "+res.status));
    return value;
  }
  function load(before?:number) {
    void perform(async()=>{
      const result = await request<Page>(before ? "?before="+before : "");
      setPage(before && page ? {...result,items:[...page.items,...result.items]} : result);
    });
  }
  function open(id:number) {
    void perform(async()=>{
      const item = await request<Thread>("/"+id);
      if (thread?.id !== id) { setDraft(drafts.current.get(id) || ""); setResolve(false); pending.current=null; }
      setThread(item);
    });
  }
  function reply() {
    if (!thread || !draft.trim()) return;
    void perform(async()=>{
      const command={ticket:thread.id,revision:thread.revision,kind:"reply",text:draft.trim(),resolve};
      const body=JSON.stringify(command);
      if (pending.current?.body!==body) pending.current={body,id:crypto.randomUUID()};
      const next=await request<Thread>("",JSON.stringify({...command,requestId:pending.current.id}));
      setThread(next);
      setPage(old=>old && {...old,items:old.items.map(row=>row.id===next.id?next:row)});
      drafts.current.delete(thread.id);
      setDraft(""); setResolve(false); pending.current=null;
    });
  }
  function download(file:Thread["media"][number]) {
    void perform(async()=>{
      const response=await fetch(base+"/attachments/"+file.id,{headers,cache:"no-store",signal:AbortSignal.timeout(30000)});
      if(!response.ok) throw new Error("附件下载失败 HTTP "+response.status);
      const url=URL.createObjectURL(await response.blob());
      const link=document.createElement("a");
      link.href=url; link.download="feedback-"+file.id+"."+file.extension; link.click();
      setTimeout(()=>URL.revokeObjectURL(url),60000);
    });
  }
  return <section id="feedback" aria-label="反馈处理" className="rounded-2xl border border-edge-strong bg-white p-5 text-sm">
    <div className="flex items-center justify-between gap-3">
      <h3 className="font-semibold">用户反馈</h3>
      <button type="button" className={button} disabled={busy} onClick={()=>thread?open(thread.id):load()}>{busy?"处理中…":page?"刷新":"查看工单"}</button>
    </div>
    {error && <p role="alert" className="mt-3 text-red-500">{error}</p>}
    {thread ? <div className="mt-4 space-y-3">
      <div className="flex items-center justify-between"><strong>#{thread.id} · {statuses[thread.status]}</strong>
        <button type="button" className={button} disabled={busy} onClick={()=>{drafts.current.set(thread.id,draft); setThread(undefined);setError("");load();}}>返回列表</button></div>
      {thread.messages.map(message=><div key={message.id} className="rounded-xl bg-bg-gray p-3">
        <div className="mb-1 text-xs text-muted">{message.support?"支持团队":"用户"} · {date(message.created)}</div>
        <p className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{message.text}</p>
      </div>)}
      {thread.device && <details><summary>设备信息</summary><dl>{Object.entries(thread.device).map(([key,value])=><div key={key} className="flex gap-3"><dt className="text-muted">{labels[key]}</dt><dd>{value}</dd></div>)}</dl></details>}
      {thread.media.map(file=><button type="button" key={file.id} disabled={busy} className={button} onClick={()=>download(file)}>下载附件 {file.id} · {file.extension}</button>)}
      <textarea aria-label="回复内容" disabled={busy} className="min-h-28 w-full rounded-lg border border-edge-strong bg-transparent p-3" placeholder="回复用户…" value={draft} maxLength={2000} onChange={e=>setDraft(e.target.value)}/>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label><input type="checkbox" disabled={busy} checked={resolve} onChange={e=>setResolve(e.target.checked)}/> 回复后标记已解决</label>
        <button type="button" className={button} onClick={reply} disabled={busy||!draft.trim()}>发送回复</button>
      </div>
    </div> : page && <div className="mt-3">
      {!page.items.length && <p className="text-muted">暂无工单</p>}
      {page.items.map(item=><button type="button" key={item.id} className="flex w-full flex-wrap items-center gap-2 border-t border-edge-strong py-3 text-left" disabled={busy} onClick={()=>open(item.id)}>
        <b>#{item.id}</b><span>{item.kind==="idea"?"建议":"问题"} · {statuses[item.status]}</span>
        <span className="min-w-0 flex-1 truncate">{item.summary}</span><span className="text-xs text-muted">{date(item.updated)}</span>
      </button>)}
      {page.next && <button type="button" disabled={busy} className={button} onClick={()=>load(page.next!)}>加载更多</button>}
    </div>}
  </section>;
}
