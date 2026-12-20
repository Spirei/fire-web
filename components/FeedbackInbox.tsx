"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { IconRefresh, IconSearch, IconX, IconPaperclip, IconLock, IconTicket } from "@tabler/icons-react";
import { useWorkspaceLocationGuard, useWorkspaceSearchParams } from "@/lib/workspacePanel";
import { useWorkspaceForeground } from "@/lib/useWorkspaceForeground";
import { useDesktopViewport } from "@/lib/useDesktopViewport";
import { platformRequest, PlatformRequestError } from "@/lib/platformRequest";
import { accountReadHeaders } from "@/lib/privateReadContext";
import { clientRequestId } from "@/lib/randomId";
import { useTicketQueue, type Queue } from "./TicketQueue";
import { Capsule, IconButton } from "./Capsule";
import AppSelect from "./AppSelect";
import styles from "./FeedbackInbox.module.css";

const statuses = { open: "待处理", answered: "已回复", resolved: "已解决" };
const priorities = { high: "高", normal: "普通", low: "低" };
const kinds = { issue: "问题反馈", idea: "优化建议" };
const priorityOptions = Object.entries(priorities).map(([value, label]) => ({ value, label: label + "优先级" }));
const kindOptions = Object.entries(kinds).map(([value, label]) => ({ value, label }));
const labels: Record<string,string> = { name:"设备", model:"型号", system:"系统", os:"系统版本", version:"应用版本", build:"构建", power:"电池状态", battery:"电量", memory:"内存", disk:"可用空间" };
const date = (seconds: number) => new Date(seconds * 1000).toLocaleString("zh-CN", { month:"numeric", day:"numeric", hour:"2-digit", minute:"2-digit", hour12:false });
const base = "/api/admin/feedback";
type Summary = {
  id: number; kind: keyof typeof kinds; status: keyof typeof statuses; priority: keyof typeof priorities;
  username: string; summary: string; updated: number; revision: number;
};
type Staff = { note: string; priority: Summary["priority"]; staffRevision: number };
type Thread = Summary & Staff & {
  messages: { id:number; support:boolean; text:string; created:number }[];
  device: Record<string,string> | null;
  media: { id:number; extension:string }[];
};
type Page = { items: Summary[]; next: number | null; queue: Queue };
type Draft = { text: string; resolve: boolean; staff?: Staff };
const blank: Draft = { text: "", resolve: false };
const failure = (e: unknown) => e instanceof Error ? e.message : "读取失败，请重试";
const lostAccess = (e: unknown) => e instanceof PlatformRequestError && [401,403].includes(e.status ?? 0);
function Status({ value }: { value: Summary["status"] }) {
  return <span className={styles.status} data-status={value}>{statuses[value]}</span>;
}

export default function FeedbackInbox({ account }: { account: string }) {
  const visible = useWorkspaceForeground();
  const here = useWorkspaceLocationGuard();
  const wide = useDesktopViewport();
  const params = useWorkspaceSearchParams();
  const { queue, sync, denied } = useTicketQueue();
  const [retired, setRetired] = useState(false);
  const [search, setSearch] = useState("");
  const [term, setTerm] = useState("");
  const [page, setPage] = useState<Page & { query: string }>();
  const [listError, setListError] = useState("");
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);
  const [saving, setSaving] = useState(false);
  const listRequest = useRef<AbortController | null>(null);
  const drafts = useRef(new Map<number,Draft>());
  const status = params.get("status") || "";
  const kind = params.get("kind") || "";
  const priority = params.get("priority") || "";
  const filters = new URLSearchParams();
  if (Object.hasOwn(statuses,status)) filters.set("status",status);
  if (Object.hasOwn(kinds,kind)) filters.set("kind",kind);
  if (Object.hasOwn(priorities,priority)) filters.set("priority",priority);
  // Keep private search terms out of the address bar and browser history.
  const query = new URLSearchParams(filters);
  if (term) query.set("q",term);
  const key = query.toString();
  const latestSeen = page?.queue?.latest ?? 0;
  const notice = !loading && page?.query === key && queue && (queue.latest ?? 0) > latestSeen
    ? (queue.incoming ?? 0) > latestSeen ? "收到新工单或用户追问" : "工单状态有更新"
    : "";
  const rows = page?.query === key ? page.items : [];
  const ticket = Number(params.get("ticket"));
  const selected = Number.isSafeInteger(ticket) && ticket > 0 ? ticket : wide ? rows[0]?.id : undefined;

  function navigate(field: string, value: string) {
    if (!here() || saving) return;
    const next = new URLSearchParams(filters);
    if (value) next.set(field,value); else next.delete(field);
    window.history.replaceState(null,"",window.location.pathname + (next.size ? "?" + next : ""));
    if (!wide) window.scrollTo(0,0);
  }
  useEffect(() => {
    const timer = window.setTimeout(() => setTerm(search.trim()), 350);
    return () => window.clearTimeout(timer);
  }, [search]);
  const retire = useCallback(() => {
    drafts.current.clear();
    setPage(undefined);
    setRetired(true);
  }, []);
  useEffect(() => { if (denied) retire(); }, [denied, retire]);
  const load = useCallback(async (cursor?: number) => {
    listRequest.current?.abort();
    const controller = listRequest.current = new AbortController();
    const args = new URLSearchParams(key);
    if (cursor) args.set("before", String(cursor));
    setLoading(true);
    setListError("");
    try {
      const result = await platformRequest<Page>(base + (args.size ? "?" + args : ""), {
        signal: controller.signal, headers: accountReadHeaders(account),
      });
      if (!controller.signal.aborted) {
        if (!cursor) sync(result.queue);
        setPage(old => ({
          query:key, queue:cursor && old?.query === key ? old.queue : result.queue, next:result.next, items:cursor && old?.query === key ? [...old.items,...result.items] : result.items,
        }));
      }
    } catch (e) {
      if (controller.signal.aborted) return;
      if (lostAccess(e)) retire(); else setListError(failure(e));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [account, key, retire, sync]);
  useEffect(() => {
    if (!visible || retired) return;
    void load();
    return () => listRequest.current?.abort();
  }, [visible, load, reload, retired]);
  function update() {
    setReload(n => n + 1);
  }
  if (denied || retired) return <div role="alert" className="p-6">当前账号或权限已变化，请重新打开工单中心。</div>;
  return <section id="feedback" className={styles.root} aria-label="工单中心">
    <header className={styles.top}>
      <h2>工单中心</h2>
      {queue && <span className={styles.muted}>{queue.pending} 待处理</span>}
      <IconButton label="刷新工单" onClick={update} disabled={loading || saving}><IconRefresh size={18}/></IconButton>
    </header>
    {notice && <div className={styles.notice} role="status">{notice}
      <Capsule size="sm" variant="secondary" disabled={saving} onClick={update}>刷新查看</Capsule>
    </div>}
    <div className={styles.grid} data-selected={!!selected}>
      <div className={styles.list}>
        <div className={styles.filters}>
          <div className={styles.switches} role="group" aria-label="工单状态">
            {Object.entries({"":"全部",...statuses}).map(([value,label]) =>
              <button key={value} type="button" aria-pressed={status === value} onClick={() => navigate("status",value)} disabled={saving}>{label}</button>)}
          </div>
          <div className={styles.search}>
            <IconSearch size={17} />
            <input aria-label="搜索工单" value={search} maxLength={80} disabled={saving} placeholder="工单号、用户或对话内容"
              onChange={e => { setSearch(e.target.value); if (ticket) navigate("ticket",""); }} />
            {search && <button type="button" aria-label="清空搜索" disabled={saving} onClick={() => { setSearch(""); setTerm(""); if (ticket) navigate("ticket",""); }}><IconX size={16}/></button>}
          </div>
          <div className={styles.pair}>
            <AppSelect ariaLabel="反馈类型" options={[{value:"",label:"全部类型"},...kindOptions]} value={kind} onChange={v => navigate("kind",v)} disabled={saving}/>
            <AppSelect ariaLabel="筛选优先级" options={[{value:"",label:"全部优先级"},...priorityOptions]} value={priority} onChange={v => navigate("priority",v)} disabled={saving}/>
          </div>
        </div>
        <div className={styles.rows} aria-busy={loading} key={key}>
          {listError && <p className={styles.error} role="alert">{listError}</p>}
          {!rows.length && !listError && <div className={styles.empty}><IconTicket size={30} stroke={1.4}/>
            {loading || page?.query !== key ? "正在读取工单…" : key ? "没有符合条件的工单" : "暂无工单"}</div>}
          {rows.map(row => <button className={styles.row} type="button" key={row.id} disabled={saving}
              aria-current={selected === row.id ? "true" : undefined} onClick={() => navigate("ticket",String(row.id))}>
            <span className={styles.line}><span className={styles.name}>#{row.id} · {row.username}</span><time>{date(row.updated)}</time></span>
            <strong>{row.summary}</strong>
            <span className={styles.line}><Status value={row.status}/>{kinds[row.kind]}
              {row.priority !== "normal" && <b data-priority={row.priority}>{priorities[row.priority]}优先级</b>}</span>
          </button>)}
          {page?.query === key && page.next && <div className="p-3 text-center">
            <Capsule variant="secondary" disabled={loading || saving} onClick={() => void load(page.next!)}>加载更多</Capsule>
          </div>}
        </div>
      </div>
      {selected ? <Conversation key={selected} account={account} id={selected} reload={reload} saving={saving}
        setSaving={setSaving} drafts={drafts.current} back={() => navigate("ticket","")} retire={retire}
        changed={() => { void load(); }} />
        : <div className={styles.empty}>选择工单查看对话</div>}
    </div>
  </section>;
}

function Conversation({ account, id, reload, drafts, saving, setSaving, back, changed, retire }: {
  account: string; id: number; reload: number; drafts: Map<number,Draft>;
  saving: boolean; setSaving: (v:boolean) => void; back: () => void; changed: () => void; retire: () => void;
}) {
  const visible = useWorkspaceForeground();
  const [thread, setThread] = useState<Thread>();
  const [draft, setDraft] = useState<Draft>(() => drafts.get(id) ?? blank);
  const [internal, setInternal] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [reading, setReading] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [threadReload, setThreadReload] = useState(0);
  const pending = useRef<{ body:string; requestId:string } | undefined>(undefined);
  const preserveError = useRef(false);
  const read = useRef<AbortController | null>(null);
  const history = useRef<HTMLDivElement>(null);
  const staff = draft.staff ?? thread;
  const conflict = staff && thread && staff.staffRevision !== thread.staffRevision;
  function edit(next:Draft) {
    setMessage("");
    if (next.staff || next.resolve || next.text) drafts.set(id,next); else drafts.delete(id);
    setDraft(next);
  }
  function editStaff(next:Staff) {
    const same = thread && next.staffRevision === thread.staffRevision
      && next.priority === thread.priority && next.note === thread.note;
    edit({...draft, staff:same ? undefined : next});
  }
  useEffect(() => {
    if (!visible) return;
    const controller = read.current = new AbortController();
    setReading(true);
    if (!preserveError.current) setError("");
    preserveError.current = false;
    platformRequest<Thread>(base + "/" + id, {
      headers: accountReadHeaders(account), signal: controller.signal,
    }).then(value => {
      if (!controller.signal.aborted) setThread(value);
    }).catch(e => {
      if (controller.signal.aborted) return;
      if (lostAccess(e)) retire();
      if (e instanceof PlatformRequestError && e.status === 404) { setThread(undefined); drafts.delete(id); }
      setError(failure(e));
    }).finally(() => { if (!controller.signal.aborted) setReading(false); });
    return () => controller.abort();
  }, [account, id, visible, reload, threadReload, retire, drafts]);
  useEffect(() => {
    const area = history.current;
    if (area && thread && thread.messages.length > 1) area.scrollTop = area.scrollHeight;
  }, [thread?.revision]);

  async function submit() {
    if (!thread || !staff || saving || reading) return;
    // Keep the two commands disjoint. The note must never be serialized into a public reply.
    const command = internal
      ? { ticket:id, kind:"triage", priority:staff.priority, note:staff.note, staffRevision:staff.staffRevision }
      : { ticket:id, kind:"reply", revision:thread.revision, text:draft.text.trim(), resolve:draft.resolve };
    const body = JSON.stringify(command);
    if (pending.current?.body !== body) pending.current = { body, requestId:clientRequestId() };
    setSaving(true); setError(""); setMessage("");
    try {
      const next = await platformRequest<Thread>(base, {
        method:"POST", headers:{...accountReadHeaders(account),"Content-Type":"application/json"},
        body:JSON.stringify({...command, requestId:pending.current.requestId}),
      });
      read.current?.abort();
      setReading(false);
      setThread(next);
      edit(internal ? {...draft, staff:undefined} : {...blank, staff:draft.staff});
      pending.current = undefined;
      setMessage(internal ? "处理信息已保存，仅管理员可见" : "已发送回复");
      changed();
    } catch (e) {
      if (lostAccess(e)) retire();
      const status = e instanceof PlatformRequestError ? e.status : undefined;
      if (status && [400, 404, 409].includes(status)) pending.current = undefined;
      setError(failure(e));
      if (status === 409) {
        preserveError.current = true;
        setThreadReload(n => n + 1);
        changed();
      }
    } finally { setSaving(false); }
  }
  async function download(file:Thread["media"][number]) {
    setDownloading(true); setError("");
    try {
      const response = await fetch(base + "/attachments/" + file.id, {
        headers:accountReadHeaders(account), cache:"no-store", signal:AbortSignal.timeout(30000),
      });
      if ([401,403].includes(response.status)) return retire();
      if (!response.ok) throw new Error("附件下载失败 HTTP " + response.status);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url; link.download = "feedback-" + file.id + "." + file.extension;
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (e) { setError(failure(e)); }
    finally { setDownloading(false); }
  }

  const disabled = reading || saving;
  return <article className={styles.detail} aria-label="工单详情" aria-busy={reading || saving}>
    <header className={styles.detailHead}>
      <button className={styles.back} type="button" onClick={back} disabled={saving}>返回列表</button>
      <strong>#{id}</strong>
      {thread && <><span className={styles.name}>{thread.username}</span><Status value={thread.status}/>
        <button type="button" className={styles.priority} data-priority={thread.priority}
          disabled={saving} onClick={() => { setInternal(true); setMessage(""); }}>{priorities[thread.priority]}优先级</button></>}
    </header>
    {error && <div role="alert" className={styles.error}>{error}</div>}
    {thread && staff && <>
      <div className={styles.history} ref={history}>
        {thread.messages.map((item,index) => <div className={styles.entry} data-support={item.support} key={item.id}>
          <div className={styles.meta}>{item.support ? "支持团队" : index ? "用户追问" : kinds[thread.kind]}
            <time>{new Date(item.created*1000).toLocaleString("zh-CN", { hour12:false })}</time>
          </div>
          <p>{item.text}</p>
          {!index && <div className={styles.files}>
            {thread.device && <details><summary>设备信息</summary>
              <dl>{Object.entries(thread.device).map(([key,value]) => <div key={key}><dt>{labels[key] ?? key}</dt><dd>{value}</dd></div>)}</dl>
            </details>}
            {thread.media.map((file,i) => <button type="button" key={file.id} disabled={downloading} onClick={() => download(file)}>
              <IconPaperclip size={15}/>下载附件 {i+1} · {file.extension}</button>)}
          </div>}
        </div>)}
      </div>
      <div className={styles.composer} data-internal={internal}>
        <div className={styles.modes}>
          <button type="button" aria-pressed={!internal} disabled={saving} onClick={() => {setInternal(false); setMessage("");}}>回复用户</button>
          <button type="button" aria-pressed={internal} disabled={saving} onClick={() => {setInternal(true); setMessage("");}}>
            <IconLock size={15}/>内部备注{staff.note ? " · 已有备注" : ""}
          </button>
        </div>
        {internal ? <>
          <div className={styles.actions}>
            <span>仅管理员可见</span>
            <AppSelect ariaLabel="设置优先级" options={priorityOptions} value={staff.priority} disabled={saving}
              onChange={priority => editStaff({note:staff.note,staffRevision:staff.staffRevision,priority:priority as Staff["priority"]})}/>
          </div>
          {conflict && <div className={styles.conflict} role="alert">
            <p>最新处理信息 · {priorities[thread.priority]}优先级</p>
            <p>{thread.note || "无备注"}</p>
            <Capsule size="sm" variant="secondary" onClick={() => { setError(""); edit({...draft,staff:undefined}); }}>使用最新内容</Capsule>
            <Capsule size="sm" variant="secondary" onClick={() => { setError(""); editStaff({...staff,staffRevision:thread.staffRevision}); }}>保留我的草稿</Capsule>
          </div>}
          <textarea key="note" aria-label="内部备注" placeholder="记录排查进度或处理建议" maxLength={2000} value={staff.note}
            disabled={saving} onChange={e => editStaff({note:e.target.value,staffRevision:staff.staffRevision,priority:staff.priority})}/>
        </> : <textarea key="reply" aria-label="回复内容" placeholder="回复用户…" maxLength={2000} value={draft.text}
          disabled={saving} onChange={e => edit({...draft,text:e.target.value})}/>}
        <div className={styles.actions}>
          {!internal && <label><input type="checkbox" checked={draft.resolve} disabled={saving}
            onChange={e => edit({...draft,resolve:e.target.checked})}/>回复后标记已解决</label>}
          <span role="status">{message}</span>
          <Capsule busy={saving} disabled={disabled || (internal ? conflict || !draft.staff : !draft.text.trim())} onClick={submit}>
            {internal ? "保存处理信息" : "发送回复"}
          </Capsule>
        </div>
      </div>
    </>}
  </article>;
}
