"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Capsule } from "@/components/Capsule";
import { platformRequest, PlatformRequestError } from "@/lib/platformRequest";
import { accountReadHeaders } from "@/lib/privateReadContext";
import { clientRequestId } from "@/lib/randomId";
import { showToast } from "@/lib/toast";

type TestResult = {
  ok: boolean;
  state: string;
  thscode?: string;
  price?: number | null;
  sourceTime?: string | null;
  elapsedMs?: number;
  upstreamRequestId?: string | null;
  testedAt?: string;
  message?: string;
  code?: number;
};

type HealthSnapshot = {
  state: string;
  degraded: boolean;
  reason?: string | null;
  message?: string;
  cooldownUntil?: string | null;
  fallbackPolicy?: {
    quotesAndHistory?: string;
    financials?: string;
  };
};

type HithinkConfig = {
  provider: string;
  providerName: string;
  baseUrl: string;
  revision: number;
  enabled: boolean;
  enableFinancials: boolean;
  enableQuotes: boolean;
  apiKeyConfigured: boolean;
  quoteSourceConfigured: boolean;
  health?: HealthSnapshot;
  lastTest: TestResult | null;
  capabilities: {
    aShareFinancials: boolean;
    aShareQuotes: boolean;
    aShareHistory: boolean;
    adjustments?: string[];
    aShareIndices?: boolean;
    aShareSpecialData?: boolean;
    newsAndNotices?: boolean;
    hkShareIpo?: boolean;
    tickerSearch: boolean;
  };
  warning?: string | null;
};

type ApiEnvelope<T> = {
  code: number;
  message: string;
  request_id: string;
  data: T;
};

function Toggle({
  checked,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean;
  onChange: () => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      disabled={disabled}
      aria-checked={checked}
      aria-label={label}
      onClick={onChange}
      className={`relative h-6 w-11 flex-none rounded-full transition-colors duration-200 disabled:opacity-50 ${
        checked ? "bg-[#34c759]" : "bg-[#e9e9ea] dark:bg-[#3a3a3c]"
      }`}
    >
      <span
        className={`absolute left-0.5 top-0.5 h-5 w-5 rounded-full shadow-sm transition-transform duration-200 ${
          checked ? "translate-x-5" : ""
        }`}
        style={{ backgroundColor: "#ffffff" }}
      />
    </button>
  );
}

export default function HithinkSettings({
  ownerId = "",
  enabled = true,
}: {
  ownerId?: string;
  enabled?: boolean;
}) {
  const [config, setConfig] = useState<HithinkConfig | null>(null);
  const [loading, setLoading] = useState(false);
  const [readError, setReadError] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);

  const [isEnabled, setIsEnabled] = useState(false);
  const [enableFinancials, setEnableFinancials] = useState(true);
  const [enableQuotes, setEnableQuotes] = useState(true);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [clearPending, setClearPending] = useState(false);
  const [testResult, setTestResult] = useState<TestResult | null>(null);

  const mounted = useRef(true);
  const saveRequestId = useRef<string | null>(null);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const loadConfig = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setReadError("");
      try {
        const res = await platformRequest<ApiEnvelope<HithinkConfig>>("/api/hithink/config", {
          signal,
          headers: accountReadHeaders(ownerId),
        });
        if (signal?.aborted || !mounted.current) return;
        if (res.code !== 0 || !res.data) throw new Error(res.message || "读取同花顺配置失败");
        setConfig(res.data);
        setIsEnabled(res.data.enabled);
        setEnableFinancials(res.data.enableFinancials);
        setEnableQuotes(res.data.enableQuotes);
        setTestResult(res.data.lastTest ?? null);
        setClearPending(false);
      } catch (error) {
        if (signal?.aborted || !mounted.current) return;
        setReadError(error instanceof Error ? error.message : "暂时无法读取同花顺配置");
      } finally {
        if (!signal?.aborted && mounted.current) setLoading(false);
      }
    },
    [ownerId],
  );

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    void loadConfig(controller.signal);
    return () => controller.abort();
  }, [enabled, loadConfig]);

  async function handleSave() {
    if (!config || saving) return;
    const trimmedKey = apiKeyInput.trim();
    const apiKeyAction = clearPending ? "clear" : trimmedKey ? "set" : "keep";
    if (apiKeyAction === "set" && !trimmedKey) {
      showToast("请输入有效的 API Key");
      return;
    }
    setSaving(true);
    const requestId = (saveRequestId.current ??= clientRequestId());
    try {
      const res = await platformRequest<ApiEnvelope<HithinkConfig>>(
        "/api/hithink/config",
        {
          method: "PUT",
          headers: { "Content-Type": "application/json", ...accountReadHeaders(ownerId) },
          body: JSON.stringify({
            requestId,
            expectedRevision: config.revision,
            enabled: isEnabled,
            enableFinancials,
            enableQuotes,
            apiKeyAction,
            ...(apiKeyAction === "set" ? { apiKey: trimmedKey } : {}),
          }),
        },
        20000,
      );
      if (!mounted.current) return;
      if (res.code !== 0 || !res.data) throw new Error(res.message || "保存失败");
      saveRequestId.current = null;
      setConfig(res.data);
      setIsEnabled(res.data.enabled);
      setEnableFinancials(res.data.enableFinancials);
      setEnableQuotes(res.data.enableQuotes);
      setApiKeyInput("");
      setClearPending(false);
      setShowKey(false);
      window.dispatchEvent(new CustomEvent("fire:settings-updated"));
      showToast(res.data.warning ? `已保存（${res.data.warning}）` : "同花顺金融数据配置已保存");
    } catch (error) {
      if (!mounted.current) return;
      if (error instanceof PlatformRequestError && [400, 401, 403, 409, 422, 429].includes(error.status ?? 0)) {
        saveRequestId.current = null;
        if (error.status === 409) void loadConfig();
      }
      showToast(error instanceof Error ? error.message : "保存失败，请重试");
    } finally {
      if (mounted.current) setSaving(false);
    }
  }

  async function handleTest() {
    if (testing) return;
    const trimmedKey = apiKeyInput.trim();
    if (!trimmedKey && !config?.apiKeyConfigured) {
      showToast("请先输入或保存 API Key");
      return;
    }
    setTesting(true);
    try {
      const res = await platformRequest<ApiEnvelope<TestResult>>(
        "/api/hithink/test",
        {
          method: "POST",
          headers: { "Content-Type": "application/json", ...accountReadHeaders(ownerId) },
          body: JSON.stringify(trimmedKey ? { apiKey: trimmedKey } : {}),
        },
        18000,
      );
      if (!mounted.current) return;
      if (res.code !== 0 || !res.data) throw new Error(res.message || "连接测试失败");
      setTestResult(res.data);
      if (res.data.ok) showToast("同花顺连接测试通过");
      else showToast(res.data.message || "连接测试未通过");
    } catch (error) {
      if (!mounted.current) return;
      const msg = error instanceof Error ? error.message : "连接测试失败";
      setTestResult({ ok: false, state: "unavailable", message: msg });
      showToast(msg);
    } finally {
      if (mounted.current) setTesting(false);
    }
  }

  const keyConfigured = Boolean(config?.apiKeyConfigured) && !clearPending;
  const statusTone =
    testResult?.ok
      ? "text-[#0fa07b]"
      : testResult && !testResult.ok
        ? "text-up"
        : keyConfigured && isEnabled
          ? "text-[#0fa07b]"
          : "text-faint";

  return (
    <div className="space-y-1">
      {readError && (
        <div className="sw-row">
          <div className="sw-row-label">
            <b className="text-up">{readError}</b>
          </div>
          <Capsule size="sm" variant="secondary" type="button" onClick={() => void loadConfig()}>
            重新读取
          </Capsule>
        </div>
      )}

      <div className="sw-row">
        <div className="sw-row-label">
          <b>启用同花顺金融数据</b>
          <span>
            {loading && !config
              ? "正在读取配置…"
              : keyConfigured
                ? isEnabled
                  ? "已启用 · fuyao.aicubes.cn"
                  : "已配置 API Key（当前停用）"
                : "未配置 API Key"}
          </span>
        </div>
        <div className="flex items-center gap-3">
          <span
            className={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ring-2 ring-white dark:ring-[#151b26] ${
              keyConfigured && isEnabled ? "bg-emerald-500" : keyConfigured ? "bg-amber-400" : "bg-slate-300 dark:bg-slate-600"
            }`}
            title={keyConfigured ? (isEnabled ? "已启用" : "已配置未启用") : "未配置"}
          />
          <Toggle
            checked={isEnabled}
            disabled={loading || saving}
            label="启用同花顺金融数据"
            onChange={() => setIsEnabled((value) => !value)}
          />
        </div>
      </div>

      <div className="sw-row">
        <div className="sw-row-label">
          <b>API Key</b>
          <span>
            {clearPending
              ? "保存后将清除已存密钥"
              : config?.apiKeyConfigured
                ? "已加密保存于服务端，留空保存则保持不变"
                : "在 fuyao.aicubes.cn/admin 申请后填入"}
          </span>
        </div>
        <div className="flex min-w-0 flex-1 items-center justify-end gap-2 sm:max-w-[360px]">
          <div className="relative min-w-0 flex-1">
            <input
              type={showKey ? "text" : "password"}
              autoComplete="off"
              spellCheck={false}
              disabled={loading || saving}
              value={apiKeyInput}
              onChange={(event) => {
                setApiKeyInput(event.target.value);
                if (clearPending) setClearPending(false);
              }}
              placeholder={
                clearPending
                  ? "待清除"
                  : config?.apiKeyConfigured
                    ? "已配置（输入新 Key 可替换）"
                    : "粘贴 X-api-key"
              }
              className="sw-row-input w-full pr-9"
              aria-label="同花顺 API Key"
            />
            <button
              type="button"
              tabIndex={-1}
              aria-label={showKey ? "隐藏 API Key" : "显示 API Key"}
              onClick={() => setShowKey((v) => !v)}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted transition-colors hover:text-ink"
            >
              {showKey ? (
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4">
                  <path d="M17.94 17.94A10.94 10.94 0 0 1 12 20C7 20 2.73 16.89 1 12c.74-2.1 2-3.95 3.62-5.38M9.9 4.24A10.94 10.94 0 0 1 12 4c5 0 9.27 3.11 11 8a11.83 11.83 0 0 1-2.16 3.19M14.12 14.12a3 3 0 1 1-4.24-4.24M1 1l22 22" />
                </svg>
              ) : (
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4">
                  <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8S1 12 1 12Z" />
                  <circle cx="12" cy="12" r="3" />
                </svg>
              )}
            </button>
          </div>
          {config?.apiKeyConfigured && (
            <Capsule
              size="sm"
              variant="secondary"
              type="button"
              disabled={saving}
              onClick={() => {
                setApiKeyInput("");
                setClearPending((prev) => !prev);
              }}
            >
              {clearPending ? "撤销清除" : "清除"}
            </Capsule>
          )}
        </div>
      </div>

      <div className="sw-row">
        <div className="sw-row-label">
          <b>A 股财务报表与估值</b>
          <span>个股详情页「财务」标签（利润表、资产负债表、现金流与指标）</span>
        </div>
        <Toggle
          checked={enableFinancials}
          disabled={loading || saving}
          label="启用 A 股财务报表与估值"
          onChange={() => setEnableFinancials((value) => !value)}
        />
      </div>

      <div className="sw-row">
        <div className="sw-row-label">
          <b>A 股行情与日 / 周 / 月 K 线</b>
          <span>
            {config?.quoteSourceConfigured
              ? "已同步至服务端 A 股数据源池 · 支持不复权 / 前复权 / 后复权"
              : "开启并保存后自动接入服务端 A 股行情与前/后/不复权 K 线"}
          </span>
        </div>
        <Toggle
          checked={enableQuotes}
          disabled={loading || saving}
          label="启用 A 股行情与日K线"
          onChange={() => setEnableQuotes((value) => !value)}
        />
      </div>

      {config?.health && (
        <div className="sw-row">
          <div className="sw-row-label">
            <b>熔断与兜底状态</b>
            <span className={config.health.degraded ? (config.health.state === "key_invalid" ? "text-up" : "text-[#e5a13b]") : "text-[#0fa07b]"}>
              {config.health.degraded
                ? `${config.health.message || "已降级回退备用源"}${config.health.cooldownUntil ? `（冷却至 ${new Date(config.health.cooldownUntil).toLocaleString("zh-CN", { hour12: false })}）` : ""}`
                : "正常 · 失效或限流时自动回退备用行情源并保留财报缓存"}
            </span>
          </div>
          <span
            className={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ring-2 ring-white dark:ring-[#151b26] ${
              !config.health.degraded
                ? "bg-emerald-500"
                : config.health.state === "key_invalid"
                  ? "bg-red-500"
                  : "bg-amber-400"
            }`}
          />
        </div>
      )}

      {testResult && (
        <div className="sw-row">
          <div className="sw-row-label">
            <b>连接状态</b>
            <span className={statusTone}>
              {testResult.ok
                ? `600519.SH ¥${testResult.price != null ? testResult.price.toLocaleString("en-US", { maximumFractionDigits: 4 }) : "—"} · ${testResult.elapsedMs ?? 0} ms`
                : testResult.message || "连接不可用"}
            </span>
          </div>
          <span className="text-[11px] text-faint">
            {testResult.testedAt ? new Date(testResult.testedAt).toLocaleString("zh-CN", { hour12: false }) : ""}
          </span>
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-3 pt-1">
        <Capsule
          size="sm"
          variant="secondary"
          type="button"
          disabled={loading || testing || (!apiKeyInput.trim() && !config?.apiKeyConfigured)}
          onClick={() => void handleTest()}
        >
          {testing ? "测试中…" : "测试连接"}
        </Capsule>
        <Capsule
          size="sm"
          variant="primary"
          type="button"
          disabled={loading || saving || !config}
          onClick={() => void handleSave()}
        >
          {saving ? "保存中…" : "保存配置"}
        </Capsule>
      </div>
    </div>
  );
}
