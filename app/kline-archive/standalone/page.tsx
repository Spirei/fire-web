import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { getWebSession } from "@/lib/auth";
import PrivateKlineArchive from "@/components/PrivateKlineArchive";

export const dynamic = "force-dynamic";

export default async function KlineArchiveStandalone({ searchParams }: { searchParams: Promise<{view?: string}> }) {
  const [request, params] = await Promise.all([headers(), searchParams]);
  const session = await getWebSession(request.get("cookie") || "");
  if (!session) redirect("/login");
  const initialTab = params.view === "securities" ? "证券详情"
    : params.view === "archived" && session.user.role === "admin" ? "已归档" : "行情数据库";
  return <main className="mx-auto min-h-[100dvh] w-full max-w-[1280px] bg-page p-4 sm:p-8">
    <h1 className="mb-5 text-2xl font-semibold text-ink">行情数据库</h1>
    <PrivateKlineArchive ownerId={session.user.id} standalone initialTab={initialTab}/>
  </main>;
}
