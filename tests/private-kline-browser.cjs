// Local, synthetic, network-isolated UI test. Optional preview output must be outside the checkout.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("@playwright/test");
const { build } = require("esbuild");
const root = path.resolve(__dirname, "..");
const out = process.env.KLINE_PREVIEWS;
const when = "2026-12-12T00:51:00Z";
const sampleDays = Array.from({ length: 130 }, (_, i) => new Date(Date.UTC(2026, 11, 11) - (129 - i) * 86400000))
  .filter((d) => d.getUTCDay() % 6)
  .map((d) => d.toISOString().slice(0, 10));
const dates = sampleDays.slice(-15);
const v = (n) => Number(n.toFixed(2));
const bars = sampleDays
  .filter((d) => d !== dates[10])
  .map((d, i) => {
    const o = 42 + i * 0.12 + Math.sin(i / 7) * 4 + Math.cos(i / 2) * 1.1;
    const c = o + 1.7 * Math.sin(i * 2.67);
    return { d, o: v(o), c: v(c), h: v(Math.max(o, c) + 0.85), l: v(Math.min(o, c) - 0.61), v: i * 100 };
  });
const items = [
  ["US", "BABA", "阿里巴巴", "gap"],
  ["HK", "00700", "腾讯控股", "close"],
  ["CN", "600519", "贵州茅台", "current"],
].map(([market, code, name, state], i) => ({
  market,
  code,
  name,
  state,
  listing_day: ["2014-09-19", "2004-06-16", "2001-08-27"][i],
  first_day: bars[0].d,
  last_day: bars.at(-1).d,
  day_count: bars.length,
  gaps: i ? [] : [dates[10]],
  last_attempt: when,
  priority: i,
}));
const markets = ["US", "HK", "CN"].map((market, i) => ({
  market,
  total: [5620, 2381, 5230][i],
  stored: [93, 29, 52][i],
  planned: [38, 17, 25][i],
  updated: [36, 17, 24][i],
  missing: i === 0 ? 1 : 0,
  failures: 0,
  watch: [23, 8, 13][i],
  traded: [5, 4, 5][i],
  added: [2, 1, 1][i],
  bars: [158023, 74901, 95763][i],
  end: dates.at(-1),
  recent: dates.map((day, j) => ({ day, present: 12, missing: [[10, 14], [], [6, 14]][i].includes(j) ? 1 : 0 })),
}));
let data = {
  owner: "ui-demo",
  canManage: true,
  isCollector: true,
  providers: { futu: "日 K 入库", yahoo: "日期对照", tencent: "实时 · 分时", eastmoney: "实时 · 分时" },
  sourceRevision: "test",
  revision: 1,
  state: "running",
  items,
  markets,
  issues: items.filter((i) => i.gaps.length),
  totals: markets.map(({ market, stored, bars }) => ({
    market,
    stored,
    bars,
    bytes: bars * 164,
    last_update: when,
  })),
  lastRun: when,
  quota: { at: when, used: 57, left: 143, budget: 19 },
  directory: {},
  config: {
    enabled: true,
    opportunistic: true,
    expandCatalog: true,
    startMinute: 510,
    duration: 30,
    dailyLimit: null,
    reserve: 20,
  },
};
(async () => {
  const result = await build({
    stdin: {
      contents: `import {useState} from "react";
import {createRoot} from "react-dom/client";
import Panel from "./components/views/KlineArchiveView";
import Archive from "./components/PrivateKlineArchive";
import Ranking from "./components/views/GlobalPreviewView";
import {WorkspaceActiveContext} from "./lib/workspacePanel";
import {paletteVariables} from "./lib/palettes";
import "./styles/palettes.css";
function Shell() {
  const [active,setActive]=useState(true);
  Object.assign(window,{setArchiveActive:setActive});
  return <WorkspaceActiveContext.Provider value={active}><Panel ownerId="ui-demo"/></WorkspaceActiveContext.Provider>;
}
const standalone = location.pathname === "/kline-archive/standalone";
document.documentElement.dataset.palette="muse";
for (const [name,value] of Object.entries(paletteVariables("muse"))) document.documentElement.style.setProperty(name,value);
createRoot(document.querySelector("main")).render(standalone
  ? <Archive ownerId="ui-demo" standalone initialTab="证券详情"/>
  : location.search ? <Ranking pageSize={5}/> : <Shell/>);`,
      resolveDir: root,
      loader: "tsx",
    },
    jsx: "automatic",
    alias: { "@": root },
    bundle: true,
    write: false,
    outfile: "test.js",
    define: { "process.env.NODE_ENV": '"production"' },
  });
  const browser = await chromium.launch({ channel: process.env.KLINE_BROWSER || "chrome", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 978, height: 640 }, deviceScaleFactor: 2 });
    await page.clock.setFixedTime(new Date(when));
    page.setDefaultTimeout(5000);
    const errors = [],
      writes = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    const url = "http://127.0.0.1:48149";
    const icons = process.env.KLINE_ASSETS
      ? JSON.parse(require("node:fs").readFileSync(process.env.KLINE_ASSETS, "utf8"))
      : {};
    const fixtureIcon =
      "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 30 30'%3E%3Ccircle cx='15' cy='15' r='14' fill='%23765bd6'/%3E%3C/svg%3E";
    const deployments = items.map((i) => ({ ...i, type: "stock", url: icons[i.code] || fixtureIcon }));
    const brokerAssets = ["富途证券", "东方财富", "雅虎行情"].map((name) => ({
      type: "broker",
      name,
      url: fixtureIcon,
    }));
    let member = false,
      seriesHold,
      rankFailure = "";
    const archiveReads = [];
    await page.route("**/*", async (route) => {
      const req = route.request(),
        u = new URL(req.url());
      if (u.origin !== url) {
        errors.push("Unexpected origin");
        return route.abort();
      }
      if (u.pathname === "/" || u.pathname === "/kline-archive/standalone")
        return route.fulfill({
          contentType: "text/html",
          body: `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><style>
        body {margin:0;padding:28px 38px;background:#f6f8f9;font:14px -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;color:#162e34}
        header {display:flex;align-items:center;justify-content:space-between;margin-bottom:22px}h1{font-weight:650;font-size:22px;margin:3px 0}
        header small {font-size:12px;color:#718288}body.dark {background:#101a1c;color:#effaf7}body.dark small{color:#97b5b2}
        .app-select-menu {position:fixed;z-index:12000;overflow:auto;background:white}
        .app-select-menu button {display:block;min-height:36px;width:100%}
        .sr-only {position:absolute;width:1px;height:1px;clip-path:inset(50%);overflow:hidden}
        @media(max-width:600px){body{padding:16px}h1{font-size:18px}}
      </style><header><div><h1>历史 K 线</h1></div></header><main></main></html>`,
        });
      if (u.pathname === "/favicon.ico") return route.fulfill({ status: 204 });
      if (u.pathname === "/api/top-stocks") {
        if (rankFailure === "gateway") return route.fulfill({ status: 503, json: { error: "上游短暂超时" } });
        if (rankFailure === "source")
          return route.fulfill({ status: 503, json: { errorCode: "ranking_snapshot_unavailable", items: [] } });
        return route.fulfill({
          json: {
            updatedAt: when,
            items: [
              {
                market: "US",
                code: "BABA",
                name: "Fixture Inc",
                marketCap: 1000000000,
                price: 50,
                changePct: null,
                type: "stock",
                logo: "",
              },
            ],
          },
        });
      }
      if (u.pathname === "/api/assets") {
        const assets =
          u.searchParams.get("type") === "market"
            ? markets
                .map((m) => ({ type: "market", market: m.market, code: m.market, url: icons[m.market] }))
                .filter((v) => v.url)
            : u.searchParams.get("type") === "broker"
              ? brokerAssets
              : deployments;
        return route.fulfill({ json: { assets } });
      }
      if (u.pathname.startsWith("/uploads/asset/market/")) return route.fulfill({ status: 404 });
      if (u.pathname === "/api/kline") return route.fulfill({ json: { closes: [42, 43, 44, 45, 48, 50] } });
      if (u.pathname === "/api/rates" || u.pathname.startsWith("/api/assets/images/")) {
        return u.pathname === "/api/rates"
          ? route.fulfill({ json: { base: "USD", rates: { USD: 1 }, quoted: ["USD"], updatedAt: 1 } })
          : route.fulfill({ status: 404 });
      }
      if (!u.pathname.startsWith("/api/fire/kline-archive")) {
        errors.push("Unexpected path " + u.pathname);
        return route.fulfill({ status: 404 });
      }
      if (req.headers()["x-alcor-expected-account"] !== data.owner) errors.push("missing identity");
      if (req.method() === "GET") archiveReads.push(u.pathname + u.search);
      if (u.pathname.endsWith("/series")) {
        if (seriesHold) await seriesHold;
        return route.fulfill({
          json: {
            item:
              u.searchParams.get("code") === "BABA"
                ? { ...items[0], name: "" }
                : items.find((i) => i.code === u.searchParams.get("code")),
            bars,
            count: bars.length,
            first: bars[0].d,
            last: bars.at(-1).d,
          },
        });
      }
      if (u.pathname.endsWith("/compare"))
        return route.fulfill({ json: { through: dates.at(-1), onlyYahoo: [dates[10]], onlyLocal: [] } });
      if (req.method() === "POST") {
        const body = req.postDataJSON();
        writes.push(body);
        if (body.action === "save")
          data = {
            ...data,
            revision: data.revision + 1,
            config: {
              ...data.config,
              startMinute: body.startMinute,
              duration: body.duration,
              enabled: body.enabled,
              opportunistic: body.opportunistic,
            },
          };
        return route.fulfill({ json: { revision: data.revision, requestId: body.requestId } });
      }
      const view = u.searchParams.get("view");
      if (view) {
        const market = u.searchParams.get("market");
        const term = u.searchParams.get("search") || "";
        const pageNumber = Number(u.searchParams.get("page") || 1);
        const catalogue = [...items,...Array.from({length:24},(_,i)=>({...items[0],code:"TEST"+i,name:"测试证券"+i}))];
        const matches = catalogue.filter(i=>(!market || i.market===market) && (i.code+i.name).toLowerCase().includes(term.toLowerCase()));
        const records = view === "archived" ? matches.map(i=>({...i,collected_at:when,days:100,weeks:20,months:5,years:1})) : matches;
        const size = view === "archived" ? 10 : 20;
        return route.fulfill({json:{owner:data.owner,sourceRevision:"test",source:"futu",
          dates:["2026-12-12"],items:records.slice((pageNumber-1)*size,pageNumber*size),
          total:records.length,pages:Math.max(1,Math.ceil(records.length/size)),page:pageNumber}});
      }
      return route.fulfill({
        json: member
          ? {
              owner: data.owner,
              canManage: false,
              isCollector: false,
              totals: data.totals,
              items,
              sourceRevision: "test",
            }
          : data,
      });
    });
    await page.goto(url);
    for (const f of result.outputFiles) if (f.path.endsWith(".css")) await page.addStyleTag({ content: f.text });
    await page.addScriptTag({ content: result.outputFiles.find((f) => f.path.endsWith(".js")).text });
    const button = (name) => page.getByRole("button", { name, exact: true });
    const verifyDetailLayout = async () => {
      const catalogue = page.getByRole("region", { name: "证券列表", exact: true });
      const detail = page.getByRole("region", { name: "证券 K 线", exact: true });
      const plot = detail.locator("svg[role=img]");
      await plot.waitFor();
      const [listRect, detailRect, plotRect] = await Promise.all([
        catalogue.boundingBox(), detail.boundingBox(), plot.boundingBox(),
      ]);
      assert.ok(Math.abs(listRect.y + listRect.height - detailRect.y - detailRect.height) <= 1);
      assert.ok(plotRect.height >= 192 && plotRect.height <= 320);
      assert.equal(await detail.evaluate(el => getComputedStyle(el).backgroundColor), "rgb(34, 36, 39)");
      await plot.click({ position: { x: 80, y: 80 } });
      await plot.locator("[data-crosshair]").waitFor();
      assert.equal(await plot.evaluate(el => getComputedStyle(el).outlineStyle), "none");
      await button("年 K").focus();
      await page.keyboard.press("Tab");
      assert.ok(await plot.evaluate(el => el === document.activeElement));
      assert.equal(await plot.evaluate(el => getComputedStyle(el).outlineStyle), "none");
      const range = await plot.getAttribute("aria-label");
      await page.keyboard.press("ArrowLeft");
      assert.notEqual(await plot.getAttribute("aria-label"), range);
      await plot.click({ position: { x: 80, y: 80 } });
      await plot.locator("[data-crosshair]").waitFor();
      assert.equal(await plot.evaluate(el => getComputedStyle(el).outlineStyle), "none");
    };
    const snap = async (name) => {
      if (name.startsWith("09") || name.startsWith("10")) {
        await page.locator("svg[role=img]").hover({ position: { x: name.startsWith("09") ? 348 : 112, y: 90 } });
        await page.locator("[data-crosshair]").waitFor();
      } else await page.mouse.move(1, 1);
      if (!name.startsWith("09") && !name.startsWith("10")) await page.evaluate(() => window.scrollTo(0, 0));
      assert.ok(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
        name + " overflows",
      );
      if (out) {
        assert.ok(!path.resolve(out).startsWith(root + path.sep));
        await page.screenshot({ path: path.join(out, name + ".png"), fullPage: true, animations: "disabled" });
      }
    };
    await page.getByRole("heading", { name: "行情数据库", exact: true }).waitFor();
    assert.equal(await page.getByRole("dialog").count(), 0, "archive opens as the workspace itself");
    await page.getByText("市场覆盖").waitFor();
    const sources = page.locator('section[aria-label="行情源"]');
    for (const name of ["富途", "腾讯", "东方财富", "Yahoo"]) {
      const logo = sources
        .locator("div")
        .filter({ has: page.getByText(name, { exact: true }) })
        .locator("img");
      await logo.first().waitFor();
    }
    assert.equal(await sources.getByText(/^[FQEY]$/).count(), 0);
    await snap("06-归档总览");
    await button("更新计划").click();
    await page.getByText("启用计划", { exact: true }).waitFor();
    await page.getByText("富途历史额度").waitFor();
    await snap("07-更新计划");
    const startTime = page.getByLabel("开始时间", { exact: true });
    await button("选择时间").scrollIntoViewIfNeeded();
    await page.evaluate(
      () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
    );
    await button("选择时间").click();
    const timeOptions = page.getByRole("listbox", { name: "选择时间" });
    await timeOptions.waitFor();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    assert.equal(await startTime.inputValue(), "08:35");
    await startTime.fill("08:37");
    const opportunistic = page.getByRole("checkbox", { name: "日常使用时顺带补齐已请求过的证券" });
    const wasChecked = await opportunistic.isChecked();
    await page.getByText("日常使用时顺带补齐已请求过的证券", { exact: true }).click();
    assert.equal(await opportunistic.isChecked(), !wasChecked);
    await page.getByLabel("补采时长", { exact: false }).fill("40");
    await button("保存计划").click();
    await page.getByText(/08:37–09:17/).waitFor();
    assert.equal(writes[0].startMinute, 517);
    assert.equal(writes[0].duration, 40);
    assert.equal(writes[0].opportunistic, !wasChecked);
    assert.equal(writes[0].dailyLimit, null);
    assert.equal(await button("任务").count(), 0);
    assert.equal(await page.getByText("富途历史额度").count(), 0);
    await button("证券详情").click();
    await page.getByRole("button", { name: /阿里巴巴/ }).click();
    await page.getByRole("heading", { name: /阿里巴巴.*US.*BABA/ }).waitFor();
    await page.getByRole("link",{name:"独立打开行情数据库"}).waitFor();
    await page.locator("svg[role=img]").waitFor();
    await page.evaluate(() => document.documentElement.classList.add("dark"));
    await verifyDetailLayout();
    await page.evaluate(() => document.documentElement.classList.remove("dark"));
    const readStart=archiveReads.length;
    const pager=page.getByRole("navigation",{name:"证券列表分页"});
    await pager.getByRole("button",{name:"下一页"}).click();
    await pager.getByText("2 / 2",{exact:true}).waitFor();
    await page.getByRole("heading",{name:/阿里巴巴/}).waitFor();
    await pager.getByRole("button",{name:"上一页"}).click();
    await pager.getByText("1 / 2",{exact:true}).waitFor();
    assert.deepEqual(archiveReads.slice(readStart).map(url=>new URL(url,"http://local").searchParams.get("view")),["securities"]);
    await button("已归档").click();
    await page.getByRole("navigation",{name:"已归档分页"}).getByText("1 / 3",{exact:true}).waitFor();
    await page.getByRole("navigation",{name:"已归档分页"}).getByRole("button",{name:"下一页"}).click();
    await page.getByRole("navigation",{name:"已归档分页"}).getByText("2 / 3",{exact:true}).waitFor();
    const archiveCalendar = button("选择归档日期");
    await archiveCalendar.click();
    const calendar = page.getByRole("dialog",{name:"归档日历"});
    const archiveDay = calendar.getByRole("button",{name:"2026-12-12",exact:true});
    await archiveDay.click();
    await page.getByRole("navigation",{name:"已归档分页"}).getByText("1 / 3",{exact:true}).waitFor();
    await archiveCalendar.click();
    assert.equal(await archiveDay.getAttribute("aria-pressed"),"true");
    await archiveDay.click();
    await page.getByText("全部日期",{exact:true}).waitFor();
    await button("证券详情").click();
    await button("月 K").click();
    assert.equal(await page.locator("svg[role=img] g").count(), new Set(bars.map((b) => b.d.slice(0, 7))).size);
    await button("年 K").click();
    assert.equal(await page.locator("svg[role=img] g").count(), 1);
    await button("周 K").click();
    await button("日 K").click();
    await page.getByText("缺失日期", { exact: false }).click();
    await snap("09-证券详情");
    await page.getByText("用 Yahoo 对照交易日期").click();
    await button("对照日期").click();
    await page.getByText(/仅 Yahoo 有/).waitFor();
    await snap("09-单股与日期对照");
    await button("手动补齐").click();
    await page.getByText(/已登记/).waitFor();
    assert.equal(writes.at(-1).code, "BABA");
    await page.setViewportSize({ width: 360, height: 720 });
    await page.evaluate(() => document.documentElement.classList.add("dark"));
    await button("日 K").waitFor();
    await snap("10-手机证券");
    await button("行情数据库").click();
    await snap("11-手机总览");
    await button("更新计划").click();
    await snap("12-手机计划");
    await button("收起计划").click();
    await button("暂停补采").click();
    await page.getByText(/计划未启用/).waitFor();
    assert.equal(writes.at(-1).enabled, false);
    // The last gap must never become the start of the initial chart window.
    bars.length = 0;
    for (let i = 0; i < 12000; i++) {
      const d = new Date(Date.UTC(2026, 11, 11) - (11999 - i) * 86400000).toISOString().slice(0, 10);
      if (d === dates[10]) continue;
      bars.push({ d, o: 10, h: 13, l: 9, c: 11, v: 1 });
    }
    await button("证券详情").click();
    await page.getByRole("button", { name: /阿里巴巴/ }).click();
    await button("月 K").click();
    assert.equal(await page.locator("svg[role=img] g").count(), 36);
    await button("年 K").click();
    assert.equal(await page.locator("svg[role=img] g").count(), 28);
    await page.getByText("1999-12-31", { exact: true }).waitFor();
    // Retain loaded candles and the selected period during refresh and workspace return.
    let releaseSeries;
    seriesHold = new Promise((resolve) => {
      releaseSeries = resolve;
    });
    await button("刷新").click();
    assert.equal(await button("年 K").getAttribute("aria-pressed"), "true");
    await page.evaluate(() => window.setArchiveActive(false));
    await page.evaluate(() => window.setArchiveActive(true));
    assert.equal(await button("年 K").getAttribute("aria-pressed"), "true");
    assert.equal(await page.locator("svg[role=img] g").count(), 28);
    seriesHold = undefined;
    releaseSeries();
    member = true;
    await button("刷新").click();
    await button("手动补齐").waitFor({ state: "detached" });
    assert.equal(await button("更新计划").count(), 0);
    assert.equal(await button("任务").count(), 0);
    assert.equal(await button("手动补齐").count(), 0);
    await button("周 K").click();
    await page.locator("svg[role=img]").hover({ position: { x: 130, y: 70 } });
    await page.locator("[data-crosshair]").waitFor();
    await page.mouse.move(1, 1);
    await page.locator("[data-crosshair]").waitFor({ state: "hidden" });
    await button("行情数据库").click();
    await page.getByText("各市场收录").waitFor();
    assert.equal(await button("更新计划").count(), 0);
    assert.equal(await page.getByText("富途历史额度").count(), 0);
    await page.setViewportSize({ width: 1180, height: 800 });
    await button("证券详情").click();
    await page.getByRole("link", { name: "独立打开行情数据库" }).click();
    await page.waitForURL(url + "/kline-archive/standalone?view=securities");
    await page.evaluate(() => document.documentElement.classList.add("dark"));
    for (const f of result.outputFiles) if (f.path.endsWith(".css")) await page.addStyleTag({ content: f.text });
    await page.addScriptTag({ content: result.outputFiles.find((f) => f.path.endsWith(".js")).text });
    assert.equal(await page.getByRole("link", { name: "返回工作区" }).getAttribute("href"), "/kline-archive");
    await verifyDetailLayout();
    await page.setViewportSize({ width: 360, height: 720 });
    await snap("独立页手机证券");
    await page.goto(url + "?ranking");
    for (const f of result.outputFiles) if (f.path.endsWith(".css")) await page.addStyleTag({ content: f.text });
    await page.addScriptTag({ content: result.outputFiles.find((f) => f.path.endsWith(".js")).text });
    await page.getByText("Fixture Inc", { exact: true }).waitFor();
    rankFailure = "gateway";
    await button("重新读取榜单").click();
    await page.getByText(/正在显示上次读取的快照/).waitFor();
    assert.equal(await page.getByText("Fixture Inc", { exact: true }).count(), 1);
    rankFailure = "source";
    await button("重新读取榜单").click();
    await page.getByText("暂无市值快照", { exact: true }).waitFor();
    assert.equal(await page.getByText("Fixture Inc", { exact: true }).count(), 0);
    rankFailure = "";
    await button("重新读取").click();
    await page.getByText("Fixture Inc", { exact: true }).waitFor();
    assert.deepEqual(errors, []);
    console.log("PASS archive workspace and standalone layout, chart focus and retention, role boundaries and ranking failures/recovery");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
