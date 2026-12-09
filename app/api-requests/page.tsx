import { cookies } from "next/headers";
import ApiRequests from "@/components/ApiRequests";
import { initialRequestLogs } from "@/lib/initialRequestLogs";
import { platformJson } from "@/lib/platformTransport";

export default async function ApiRequestsPage({ searchParams }: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const [values, jar] = await Promise.all([searchParams, cookies()]);
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (typeof value === "string") query.set(key, value);
    else if (value?.length) query.set(key, value[0]);
  }
  const headers = { cookie: jar.toString(), "x-alcor-request-log-timing": "1" };
  const initial = await initialRequestLogs(query, path => platformJson(path, headers, { signal: AbortSignal.timeout(8000) })).catch(() => undefined);
  return <main className="rq-page"><div className="rq-page-inner"><ApiRequests standalone initial={initial} /></div></main>;
}
