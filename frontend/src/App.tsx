import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ArrowRight,
  Bell,
  Check,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  Clock3,
  Copy,
  Database,
  LayoutDashboard,
  LogOut,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
  TrendingDown,
  TrendingUp,
  Wifi,
  X,
} from "lucide-react";

import { ApiError, request } from "./api";
import { CvdEvidence } from "./cvd/CvdEvidence";
import { CvdRuleFields } from "./cvd/CvdRuleFields";
import { CvdHealthPage, CvdModeNotice, CvdRuleStatus } from "./cvd/CvdStatus";
import { directionNames, statusFor, waits } from "./cvd/format";
import {
  coverageId,
  type CvdEvidence as CvdEvidenceSnapshot,
  type CvdParameters,
  type CvdStatusResponse,
  type CvdStatusState,
  type Direction,
  type Interval,
} from "./cvd/types";

const DELETE_DELAY_MS = 10_000;
const PAGE_SIZE = 100;
type Mode = "normal" | "ring";
type Market = {
  id: string;
  coin: string;
  symbol: string;
  availability: string;
  tick_size: string | null;
  reason: string | null;
};
type PriceParameters = Record<string, string | number | boolean | null>;
type RuleSnapshot = {
  id: string;
  version: number;
  name: string;
  market_id: string;
  delivery_mode: Mode;
} & (
  | { type: "price_level" | "price_move"; parameters: PriceParameters }
  | { type: "cvd_divergence"; parameters: CvdParameters }
);
type Rule = RuleSnapshot & {
  lifecycle: "active" | "paused" | "completed";
  monitor_status: string;
  monitor_reason: string | null;
  created_at: string;
  updated_at: string;
};
type PendingDelete = Pick<Rule, "id" | "name"> & {
  deadline: number;
  sending: boolean;
};
type Delivery = {
  mode: string;
  final_channel: string | null;
  fallback_triggered: boolean;
  status: string;
  attempt_count: number;
  last_attempt_at: string | null;
  accepted_at: string | null;
  error_code: string | null;
};
type Event = {
  id: string;
  kind: string;
  rule_id: string | null;
  market_id: string | null;
  title: string;
  occurred_at: string;
  created_at: string;
  delivery: Delivery;
  rule_snapshot?: RuleSnapshot | null;
  evidence?:
    | CvdEvidenceSnapshot
    | (Record<string, unknown> & { kind: "price_level" | "price_move" })
    | null;
  data_revised?: boolean | null;
};
type Health = {
  market_id: string;
  status: string;
  ws_connected: boolean;
  last_trade: { price: string; traded_at: string; trade_id: string } | null;
  last_received_at: string | null;
  last_gap_at: string | null;
  reason: string | null;
};
type LatestPrice = {
  market_id: string;
  price: string | null;
  status: Health["status"];
  reason: string | null;
};
type Session = { username: string; csrf_token: string; expires_at: string };
type Page<T> = { items: T[]; page: number; limit: number; total: number };

async function listRules() {
  const first = await request<Page<Rule>>(`/rules?page=1&limit=${PAGE_SIZE}`);
  const rules = new Map(first.items.map((rule) => [rule.id, rule]));
  const pages = Math.ceil(first.total / first.limit);
  for (let page = 2; page <= pages; page++) {
    const next = await request<Page<Rule>>(
      `/rules?page=${page}&limit=${PAGE_SIZE}`,
    );
    for (const rule of next.items) rules.set(rule.id, rule);
  }
  return [...rules.values()];
}

async function listEvents(page: number) {
  const result = await request<Page<Event>>(
    `/events?page=${page}&limit=${PAGE_SIZE}`,
  );
  const last = Math.max(1, Math.ceil(result.total / result.limit));
  return page <= last
    ? result
    : request<Page<Event>>(`/events?page=${last}&limit=${PAGE_SIZE}`);
}

type View = "rules" | "events" | "health" | "cvd-health";
type Draft = {
  market_id: string;
  type: Rule["type"];
  cvd_name: string;
  cvd_interval: Interval;
  cvd_direction: Direction;
  enabled: boolean;
  direction: string;
  target_price: string;
  lower: string;
  upper: string;
  notify_if_inside_on_enable: boolean;
  repeat: boolean;
  window_seconds: string;
  up_pct: string;
  down_pct: string;
  cooldown_seconds: string;
  delivery_mode: Mode;
};

const emptyDraft = (marketId = ""): Draft => ({
  market_id: marketId,
  type: "price_level",
  cvd_name: "",
  cvd_interval: "15m",
  cvd_direction: "bottom",
  enabled: true,
  direction: "up",
  target_price: "",
  lower: "",
  upper: "",
  notify_if_inside_on_enable: false,
  repeat: false,
  window_seconds: "300",
  up_pct: "",
  down_pct: "",
  cooldown_seconds: "60",
  delivery_mode: "normal",
});
function draftFromRule(rule: Rule): Draft {
  if (rule.type === "cvd_divergence") {
    return {
      ...emptyDraft(rule.market_id),
      type: rule.type,
      cvd_name: rule.name,
      cvd_interval: rule.parameters.interval,
      cvd_direction: rule.parameters.direction,
      enabled: rule.lifecycle === "active",
      delivery_mode: rule.delivery_mode,
    };
  }
  return {
    ...emptyDraft(rule.market_id),
    type: rule.type,
    direction: String(rule.parameters.direction ?? "up"),
    target_price: String(rule.parameters.target_price ?? ""),
    lower: String(rule.parameters.lower ?? ""),
    upper: String(rule.parameters.upper ?? ""),
    notify_if_inside_on_enable:
      rule.parameters.notify_if_inside_on_enable === true,
    repeat: rule.parameters.repeat === true,
    window_seconds: String(rule.parameters.window_seconds ?? 300),
    up_pct: String(rule.parameters.up_pct ?? ""),
    down_pct: String(rule.parameters.down_pct ?? ""),
    cooldown_seconds: String(rule.parameters.cooldown_seconds ?? 60),
    delivery_mode: rule.delivery_mode,
  };
}

function ruleParameters(draft: Draft): PriceParameters {
  if (draft.type === "cvd_divergence") {
    return {
      interval: draft.cvd_interval,
      direction: draft.cvd_direction,
      coverage_id: coverageId,
    };
  }
  if (draft.type === "price_move") {
    return {
      window_seconds: Number(draft.window_seconds),
      cooldown_seconds: Number(draft.cooldown_seconds),
      ...(draft.up_pct.trim() ? { up_pct: draft.up_pct.trim() } : {}),
      ...(draft.down_pct.trim() ? { down_pct: draft.down_pct.trim() } : {}),
    };
  }
  if (draft.direction === "enter_range") {
    return {
      direction: draft.direction,
      lower: draft.lower.trim(),
      upper: draft.upper.trim(),
      notify_if_inside_on_enable: draft.notify_if_inside_on_enable,
      repeat: draft.repeat,
    };
  }
  return {
    direction: draft.direction,
    target_price: draft.target_price.trim(),
    repeat: draft.repeat,
  };
}
const money = (value: unknown, digits = 2) =>
  value == null || value === ""
    ? "—"
    : Number(value).toLocaleString("en-US", {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      });
const date = (value: string | null | undefined) =>
  value
    ? new Date(value).toLocaleString("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      })
    : "尚无成交";
const coinOf = (id: string, markets: Market[]) =>
  markets.find((market) => market.id === id)?.coin ??
  id.split(":").pop()?.replace("USDT", "") ??
  "—";
const numberLabel = (value: string) => {
  if (!value) return "…";
  const match = /^\+?(\d*)(?:\.(\d+))?$/.exec(value.trim());
  if (!match) return value;
  const [, whole, fraction] = match;
  const integer = (whole || "0").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return fraction ? `${integer}.${fraction}` : integer;
};
const directionLabel = (value: unknown) =>
  ({
    up: "向上穿越",
    down: "向下穿越",
    any: "双向穿越",
    enter_range: "进入区间",
  })[String(value) as "up" | "down" | "any" | "enter_range"] ?? "—";
const quoteMarkets = (markets: Market[]) =>
  ["BTC", "ETH"].flatMap((coin) => {
    const market = markets.find((item) => item.coin === coin);
    return market ? [market] : [];
  });
const percentLabel = (value: string) => `${value || "…"}%`;
const generatedRuleName = (draft: Draft, markets: Market[]) => {
  const coin = coinOf(draft.market_id, markets);
  if (draft.type === "cvd_divergence") {
    return `${coin} ${draft.cvd_interval} ${directionNames[draft.cvd_direction]}`;
  }
  if (draft.type === "price_level") {
    if (draft.direction === "enter_range") {
      const name = `${coin} ${numberLabel(draft.lower)}–${numberLabel(draft.upper)} 区间警报`;
      return name.length <= 80
        ? name
        : `${coin} ${draft.lower.trim()}–${draft.upper.trim()} 区间警报`;
    }
    return `${coin} ${numberLabel(draft.target_price)} ${directionLabel(draft.direction)}警报`;
  }
  const movements = [
    draft.up_pct ? `急涨${percentLabel(draft.up_pct)}` : "",
    draft.down_pct ? `急跌${percentLabel(draft.down_pct)}` : "",
  ].filter(Boolean);
  if (movements.length === 0) movements.push("急涨…", "急跌…");
  return `${coin} ${movements.join(" ")} 警报`;
};
const statusLabel = (value: string) =>
  ({
    pending: "等待发送",
    sending: "发送中",
    channel_accepted: "渠道已接收",
    failed: "发送失败",
    expired: "已过期",
    live: "实时",
    stale: "暂时无成交",
    disconnected: "已断开",
    unavailable: "不可用",
    monitoring: "监控中",
    warming_up: "预热中",
    cooling: "冷却中",
    data_unavailable: "数据不可用",
    active: "已启用",
    paused: "已暂停",
    completed: "已完成",
    idle: "未运行",
  })[value] ?? value;

function dialogKeys(
  event: React.KeyboardEvent<HTMLElement>,
  close: () => void,
) {
  if (event.key === "Escape") {
    event.preventDefault();
    close();
    return;
  }
  if (event.key !== "Tab") return;
  const focusable = Array.from(
    event.currentTarget.querySelectorAll<HTMLElement>(
      "button:not(:disabled), input:not(:disabled), select:not(:disabled), summary, a[href]",
    ),
  ).filter((element) => element.getClientRects().length > 0);
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && event.target === first && last) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && event.target === last && first) {
    event.preventDefault();
    first.focus();
  }
}

function linkedEventId() {
  const hash = /^#event=(.+)$/.exec(location.hash);
  const legacy = /^\/events\/([^/]+)\/?$/.exec(location.pathname);
  const encoded = hash?.[1] ?? legacy?.[1];
  if (!encoded) return null;
  try {
    return decodeURIComponent(encoded);
  } catch {
    return null;
  }
}

function sameParameters(previous: PriceParameters, next: PriceParameters) {
  return (
    Object.keys(previous).length === Object.keys(next).length &&
    Object.keys(next).every((key) => previous[key] === next[key])
  );
}

const fieldNames: Record<string, string> = {
  market_id: "币种",
  name: "规则名称",
  "parameters.interval": "周期",
  "parameters.direction": "背离方向",
  "parameters.coverage_id": "数据源",
  delivery_mode: "通知方式",
  enabled: "启用状态",
};

function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [loggingOut, setLoggingOut] = useState(false);
  const [checking, setChecking] = useState(true);
  const [view, setView] = useState<View>(() =>
    linkedEventId() ? "events" : "rules",
  );
  const [markets, setMarkets] = useState<Market[]>([]);
  const [rules, setRules] = useState<Rule[]>([]);
  const [events, setEvents] = useState<Page<Event>>({
    items: [],
    page: 1,
    total: 0,
    limit: PAGE_SIZE,
  });
  const eventPageRequest = useRef(1);
  const [eventPageLoading, setEventPageLoading] = useState(false);
  const [health, setHealth] = useState<Health[]>([]);
  const [prices, setPrices] = useState<LatestPrice[]>([]);
  const refreshSequence = useRef(0);
  const [cvdState, setCvdState] = useState<CvdStatusState>({
    snapshot: null,
    error: null,
  });
  const [workspaceLoading, setWorkspaceLoading] = useState(true);
  const [error, setError] = useState("");
  const [workspaceError, setWorkspaceError] = useState("");
  const [toast, setToast] = useState("");
  const [modal, setModal] = useState<"rule" | null>(null);
  const [eventId, setEventId] = useState(linkedEventId);
  const [eventError, setEventError] = useState("");
  const [eventRefresh, setEventRefresh] = useState(0);
  const [selectedEvent, setSelectedEvent] = useState<Event | null>(null);
  const [draft, setDraft] = useState<Draft>(emptyDraft());
  const [editing, setEditing] = useState<Rule | null>(null);
  const [busy, setBusy] = useState(false);
  const saving = useRef(false);
  const [ruleError, setRuleError] = useState("");
  const [ruleFields, setRuleFields] = useState<Record<string, string>>({});
  const [conflict, setConflict] = useState(false);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [pendingDeletes, setPendingDeletes] = useState<PendingDelete[]>([]);
  const deleteTimers = useRef(new Map<string, number>());
  const [filterCoin, setFilterCoin] = useState("");
  const [filterType, setFilterType] = useState("");
  const [filterLife, setFilterLife] = useState("");
  const [testBusy, setTestBusy] = useState("");
  const [search, setSearch] = useState("");

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [view]);

  const notify = useCallback((message: string) => {
    setToast(message);
    window.setTimeout(() => setToast(""), 3200);
  }, []);
  const clearDeleteTimers = useCallback(() => {
    for (const timer of deleteTimers.current.values())
      window.clearTimeout(timer);
    deleteTimers.current.clear();
  }, []);
  useEffect(() => clearDeleteTimers, [clearDeleteTimers]);
  const resetSession = useCallback(() => {
    refreshSequence.current++;
    clearDeleteTimers();
    setPendingDeletes([]);
    setSession(null);
    setModal(null);
    setSelectedEvent(null);
    setMarkets([]);
    setRules([]);
    setEvents({ items: [], page: 1, total: 0, limit: PAGE_SIZE });
    setEventPageLoading(false);
    eventPageRequest.current = 1;
    setHealth([]);
    setPrices([]);
    setWorkspaceLoading(true);
    setCvdState({ snapshot: null, error: null });
    setToast("");
    setError("");
    setWorkspaceError("");
  }, [clearDeleteTimers]);

  const reload = useCallback(async () => {
    const sequence = ++refreshSequence.current;
    const cvdRequest = request<CvdStatusResponse>("/cvd/status").then(
      (snapshot) => {
        if (sequence === refreshSequence.current)
          setCvdState({ snapshot, error: null });
      },
      (cause: unknown) => {
        if (sequence !== refreshSequence.current) return;
        if (cause instanceof ApiError && cause.status === 401) {
          resetSession();
          return;
        }
        setCvdState((current) => ({
          ...current,
          error: cause instanceof Error ? cause.message : "请稍后刷新重试。",
        }));
      },
    );
    try {
      const [marketResult, ruleResult, eventResult, healthResult] =
        await Promise.all([
          request<{ items: Market[] }>("/markets"),
          listRules(),
          listEvents(eventPageRequest.current),
          request<{ items: Health[] }>("/data-health"),
        ]);
      if (sequence !== refreshSequence.current) return;
      setMarkets(marketResult.items);
      setRules(ruleResult);
      setEvents(eventResult);
      eventPageRequest.current = eventResult.page;
      setEventPageLoading(false);
      setHealth(healthResult.items);
      setWorkspaceLoading(false);
      setWorkspaceError("");
      const quotes = await Promise.allSettled(
        quoteMarkets(marketResult.items).map(({ id }) =>
          request<LatestPrice>(`/markets/${encodeURIComponent(id)}/price`),
        ),
      );
      if (sequence !== refreshSequence.current) return;
      setPrices(
        quotes.flatMap((quote) =>
          quote.status === "fulfilled" ? [quote.value] : [],
        ),
      );
    } catch (cause) {
      if (sequence !== refreshSequence.current) return;
      if (cause instanceof ApiError && cause.status === 401) resetSession();
      else {
        setWorkspaceLoading(false);
        setEventPageLoading(false);
        setWorkspaceError(
          cause instanceof Error ? cause.message : "读取数据失败",
        );
      }
    } finally {
      await cvdRequest;
    }
  }, [resetSession]);

  useEffect(() => {
    const abort = new AbortController();
    request<Session>("/session", { signal: abort.signal })
      .then((value) => {
        if (abort.signal.aborted) return;
        setSession(value);
        void reload();
      })
      .catch(() => undefined)
      .finally(() => {
        if (!abort.signal.aborted) setChecking(false);
      });
    return () => abort.abort();
  }, [reload]);

  useEffect(() => {
    if (!session) return;
    const refreshVisible = () => {
      if (document.visibilityState === "visible") void reload();
    };
    const resume = () => {
      if (document.visibilityState !== "visible") return;
      void reload();
      setEventRefresh((current) => current + 1);
    };
    const timer = window.setInterval(refreshVisible, 15000);
    document.addEventListener("visibilitychange", resume);
    return () => {
      document.removeEventListener("visibilitychange", resume);
      window.clearInterval(timer);
    };
  }, [session, reload]);

  useEffect(() => {
    const sync = () => {
      const id = linkedEventId();
      setEventId(id);
      if (id) {
        setView("events");
        setModal(null);
      }
    };
    window.addEventListener("hashchange", sync);
    window.addEventListener("popstate", sync);
    return () => {
      window.removeEventListener("hashchange", sync);
      window.removeEventListener("popstate", sync);
    };
  }, []);

  useEffect(() => {
    if (!session || !eventId) return;
    const abort = new AbortController();
    setEventError("");
    request<Event>(`/events/${encodeURIComponent(eventId)}`, {
      signal: abort.signal,
    })
      .then((value) => {
        if (!abort.signal.aborted) setSelectedEvent(value);
      })
      .catch((cause) => {
        if (abort.signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 401) resetSession();
        else
          setEventError(
            cause instanceof Error ? cause.message : "读取事件失败",
          );
      });
    return () => abort.abort();
  }, [session, eventId, eventRefresh, resetSession]);

  const resetRuleFeedback = () => {
    setRuleError("");
    setRuleFields({});
    setConflict(false);
  };
  const setRuleDraft: typeof setDraft = (next) => {
    setDraft(next);
    setRuleError("");
    setRuleFields({});
  };
  const openCreate = (source?: Rule) => {
    setEditing(null);
    resetRuleFeedback();
    if (!source)
      setDraft(
        emptyDraft(
          markets.find((market) => market.availability === "supported")?.id ??
            markets[0]?.id ??
            "",
        ),
      );
    else setDraft({ ...draftFromRule(source), enabled: true });
    setModal("rule");
  };
  const openEdit = (rule: Rule) => {
    setEditing(rule);
    resetRuleFeedback();
    setDraft(draftFromRule(rule));
    setModal("rule");
  };
  const saveRule = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!session || saving.current) return;
    const parameters = ruleParameters(draft);
    if (
      draft.type === "price_move" &&
      !parameters.up_pct &&
      !parameters.down_pct
    ) {
      setRuleError("请至少填写一个涨跌阈值。");
      return;
    }
    const previous = editing ? ruleParameters(draftFromRule(editing)) : null;
    const conditionsChanged =
      !previous || !sameParameters(previous, parameters);
    const isCvd = draft.type === "cvd_divergence";
    const enabling = draft.enabled && editing?.lifecycle === "paused";
    if (isCvd && (conditionsChanged || enabling)) {
      const item = statusFor(cvdState, draft.market_id, draft.cvd_interval);
      if (
        !cvdState.snapshot ||
        cvdState.error ||
        cvdState.snapshot.mode === "off" ||
        !item?.supported ||
        !item.directions.includes(draft.cvd_direction)
      ) {
        setRuleError("此币种、周期和方向当前不可保存，请检查 CVD 数据状态。");
        return;
      }
    }
    saving.current = true;
    setBusy(true);
    setRuleError("");
    setRuleFields({});
    try {
      const name =
        (isCvd ? draft.cvd_name.trim() : "") ||
        generatedRuleName(draft, markets);
      if (editing) {
        const changes = {
          ...(name !== editing.name ? { name } : {}),
          ...(draft.delivery_mode !== editing.delivery_mode
            ? { delivery_mode: draft.delivery_mode }
            : {}),
          ...(conditionsChanged ? { parameters } : {}),
          ...(isCvd && draft.enabled !== (editing.lifecycle === "active")
            ? { enabled: draft.enabled }
            : {}),
        };
        if (!Object.keys(changes).length) {
          setModal(null);
          return;
        }
        await request<Rule>(
          `/rules/${encodeURIComponent(editing.id)}`,
          {
            method: "PATCH",
            body: JSON.stringify({
              version: editing.version,
              ...changes,
            }),
          },
          session.csrf_token,
        );
      } else {
        await request<Rule>(
          "/rules",
          {
            method: "POST",
            body: JSON.stringify({
              name,
              market_id: draft.market_id,
              type: draft.type,
              parameters,
              delivery_mode: draft.delivery_mode,
              enabled: isCvd ? draft.enabled : true,
            }),
          },
          session.csrf_token,
        );
      }
      setModal(null);
      await reload();
      notify(editing ? "规则已保存" : "规则已创建");
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 401) {
        resetSession();
      } else if (
        editing &&
        cause instanceof ApiError &&
        cause.code === "version_conflict"
      ) {
        try {
          const latest = await request<Rule>(
            `/rules/${encodeURIComponent(editing.id)}`,
          );
          const before = draftFromRule(editing);
          const fresh = draftFromRule(latest);
          setDraft((current) => {
            const changed = Object.entries(current).filter(
              ([key, value]) => value !== before[key as keyof Draft],
            );
            return { ...fresh, ...Object.fromEntries(changed) };
          });
          setEditing(latest);
          setRules((current) =>
            current.map((item) => (item.id === latest.id ? latest : item)),
          );
          setConflict(true);
        } catch (refreshError) {
          if (refreshError instanceof ApiError && refreshError.status === 401)
            resetSession();
          else
            setRuleError(
              refreshError instanceof Error
                ? refreshError.message
                : "无法读取最新规则，请重试。",
            );
        }
      } else {
        setRuleError(cause instanceof Error ? cause.message : "保存失败");
        if (cause instanceof ApiError) setRuleFields(cause.fields ?? {});
      }
    } finally {
      saving.current = false;
      setBusy(false);
    }
  };
  const toggleRule = async (rule: Rule) => {
    if (!session || togglingId) return;
    setTogglingId(rule.id);
    try {
      await request<Rule>(
        `/rules/${rule.id}`,
        {
          method: "PATCH",
          body: JSON.stringify({
            version: rule.version,
            enabled: rule.lifecycle === "paused",
          }),
        },
        session.csrf_token,
      );
      await reload();
      notify(rule.lifecycle === "paused" ? "规则已恢复" : "规则已暂停");
    } catch (cause) {
      if (
        cause instanceof ApiError &&
        (cause.status === 409 || cause.status === 404)
      ) {
        await reload();
        setError(
          cause.status === 404
            ? "该规则已被删除。"
            : "规则状态已变化，列表已刷新。请确认后再操作。",
        );
      } else {
        setError(cause instanceof Error ? cause.message : "规则状态更新失败");
      }
    } finally {
      setTogglingId(null);
    }
  };
  const submitDelete = async (rule: Rule, csrf: string) => {
    setPendingDeletes((current) =>
      current.map((item) =>
        item.id === rule.id ? { ...item, sending: true } : item,
      ),
    );
    try {
      await request<void>(
        `/rules/${encodeURIComponent(rule.id)}?version=${rule.version}`,
        { method: "DELETE" },
        csrf,
      );
      setRules((current) => current.filter(({ id }) => id !== rule.id));
      await reload();
      notify("规则已删除");
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 404) {
        setRules((current) => current.filter(({ id }) => id !== rule.id));
        await reload();
        notify("该规则已被删除");
      } else {
        await reload();
        setError(
          cause instanceof ApiError && cause.code === "version_conflict"
            ? "规则版本已变化，请查看最新规则后重新删除。"
            : `删除规则失败：${cause instanceof Error ? cause.message : "请稍后重试。"}`,
        );
      }
    } finally {
      setPendingDeletes((current) =>
        current.filter(({ id }) => id !== rule.id),
      );
    }
  };
  const scheduleDelete = (rule: Rule) => {
    if (!session || deleteTimers.current.has(rule.id)) return;
    const deadline = performance.now() + DELETE_DELAY_MS;
    const timer = window.setTimeout(() => {
      deleteTimers.current.delete(rule.id);
      void submitDelete(rule, session.csrf_token);
    }, DELETE_DELAY_MS);
    deleteTimers.current.set(rule.id, timer);
    setPendingDeletes((current) => [
      ...current,
      { id: rule.id, name: rule.name, deadline, sending: false },
    ]);
  };
  const undoDelete = (id: string) => {
    const timer = deleteTimers.current.get(id);
    if (timer === undefined) return;
    window.clearTimeout(timer);
    deleteTimers.current.delete(id);
    setPendingDeletes((current) => current.filter((item) => item.id !== id));
  };
  const sendTest = async (mode: "normal" | "ring" | "email") => {
    if (!session) return;
    setTestBusy(mode);
    setError("");
    try {
      const result = await request<{ event_id: string }>(
        "/notifications/test",
        { method: "POST", body: JSON.stringify({ mode }) },
        session.csrf_token,
      );
      await reload();
      openEvent(result.event_id);
      notify("测试通知已进入发送队列");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "通知测试失败");
    } finally {
      setTestBusy("");
    }
  };
  const openEvent = (id: string) => {
    setModal(null);
    setSelectedEvent(null);
    setEventError("");
    setEventId(id);
    history.pushState(
      { workbenchEvent: true },
      "",
      `/#event=${encodeURIComponent(id)}`,
    );
  };
  const closeEvent = () => {
    setEventId(null);
    setSelectedEvent(null);
    setEventError("");
    if (history.state?.workbenchEvent) history.back();
    else history.replaceState(null, "", "/");
  };
  const logout = async () => {
    if (!session || loggingOut) return;
    setLoggingOut(true);
    setError("");
    try {
      await request<void>("/session", { method: "DELETE" }, session.csrf_token);
    } catch (cause) {
      if (!(cause instanceof ApiError && cause.status === 401)) {
        setError(cause instanceof Error ? cause.message : "退出登录失败");
        return;
      }
    } finally {
      setLoggingOut(false);
    }
    resetSession();
  };
  const filteredRules = useMemo(
    () =>
      rules.filter(
        (rule) =>
          !pendingDeletes.some(({ id }) => id === rule.id) &&
          (!filterCoin || coinOf(rule.market_id, markets) === filterCoin) &&
          (!filterType || rule.type === filterType) &&
          (!filterLife || rule.lifecycle === filterLife) &&
          (!search || rule.name.toLowerCase().includes(search.toLowerCase())),
      ),
    [
      rules,
      pendingDeletes,
      markets,
      filterCoin,
      filterType,
      filterLife,
      search,
    ],
  );
  const supported = markets.filter(
    (market) => market.availability === "supported",
  );

  if (checking)
    return (
      <div className="boot">
        <div className="brand-mark">
          <Activity size={20} />
        </div>
        <span>正在连接行情工作台</span>
      </div>
    );
  if (!session)
    return (
      <Login
        returningToEvent={Boolean(eventId)}
        onLogin={(value) => {
          setSession(value);
          void reload();
        }}
      />
    );

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#top">
          <span className="brand-mark">
            <Activity size={19} strokeWidth={2.4} />
          </span>
          <span>
            行情预警<span className="brand-light">工作台</span>
          </span>
        </a>
        <div className="side-label">工作区</div>
        <nav className="side-nav" aria-label="主导航">
          <NavButton
            active={view === "rules"}
            onClick={() => setView("rules")}
            icon={<LayoutDashboard size={18} />}
            label="规则管理"
            count={rules.filter((rule) => rule.lifecycle === "active").length}
          />
          <NavButton
            active={view === "events"}
            onClick={() => setView("events")}
            icon={<Clock3 size={18} />}
            label="触发事件"
          />
          <NavButton
            active={view === "health"}
            onClick={() => setView("health")}
            icon={<Activity size={18} />}
            label="行情与通知"
          />
          <NavButton
            active={view === "cvd-health"}
            onClick={() => setView("cvd-health")}
            icon={<Database size={18} />}
            label="CVD 数据健康"
          />
        </nav>
        <div className="sidebar-bottom">
          <div className="connection-chip">
            <span className="pulse-dot" />
            <span>Binance 永续行情</span>
            <ChevronDown size={14} />
          </div>
          <div className="account">
            <div className="avatar">
              {session.username.slice(0, 1).toUpperCase()}
            </div>
            <div className="account-copy">
              <strong>{session.username}</strong>
              <span>个人工作区</span>
            </div>
            <button
              className="icon-button"
              aria-label="退出登录"
              title="退出登录"
              disabled={loggingOut}
              onClick={() => void logout()}
            >
              <LogOut size={17} />
            </button>
          </div>
        </div>
      </aside>
      <main className="main-area">
        <header className="mobile-top">
          <MobileAccount
            username={session.username}
            loggingOut={loggingOut}
            onLogout={() => void logout()}
          />
          <span className="mobile-brand">
            <span className="brand-mark">
              <Activity size={17} />
            </span>
            行情预警
          </span>
          <button
            className="icon-button"
            aria-label="刷新数据"
            onClick={() => void reload()}
          >
            <RefreshCw size={17} />
          </button>
        </header>
        {(error || workspaceError) && (
          <div className="error-banner" role="alert">
            <CircleHelp size={17} />
            <span>{error || workspaceError}</span>
            <button
              aria-label="关闭提示"
              onClick={() => {
                if (error) setError("");
                else setWorkspaceError("");
              }}
            >
              <X size={16} />
            </button>
          </div>
        )}
        {view === "rules" && (
          <section className="page-wrap">
            <div className="page-heading">
              <div>
                <div className="heading-line">
                  <h1>规则管理</h1>
                  <span className="live-label">
                    <i />
                    实时行情
                  </span>
                </div>
                <p>管理价格与 CVD 背离提醒。</p>
              </div>
              <button className="primary-button" onClick={() => openCreate()}>
                <Plus size={17} />
                新建规则
              </button>
            </div>
            <MarketStrip markets={markets} health={health} prices={prices} />
            {rules.some((rule) => rule.type === "cvd_divergence") && (
              <CvdModeNotice state={cvdState} />
            )}
            <section className="content-panel rules-panel">
              <div className="panel-heading">
                <div>
                  <h2>预警规则</h2>
                  <span className="result-count">
                    {filteredRules.length} 条规则
                  </span>
                </div>
                <div className="toolbar">
                  <label className="search-box">
                    <Search size={16} />
                    <input
                      value={search}
                      onChange={(event) => setSearch(event.target.value)}
                      placeholder="搜索规则"
                    />
                  </label>
                  <FilterSelect
                    value={filterCoin}
                    label="币种"
                    onChange={setFilterCoin}
                    options={[
                      ["", "全部币种"],
                      ...["BTC", "ETH", "DOGE", "SOL", "BNB"].map(
                        (coin) => [coin, coin] as [string, string],
                      ),
                    ]}
                  />
                  <FilterSelect
                    value={filterType}
                    label="类型"
                    onChange={setFilterType}
                    options={[
                      ["", "全部类型"],
                      ["price_level", "到价提醒"],
                      ["price_move", "急涨急跌"],
                      ["cvd_divergence", "CVD 背离"],
                    ]}
                  />
                  <FilterSelect
                    value={filterLife}
                    label="状态"
                    onChange={setFilterLife}
                    options={[
                      ["", "全部状态"],
                      ["active", "已启用"],
                      ["paused", "已暂停"],
                      ["completed", "已完成"],
                    ]}
                  />
                </div>
              </div>
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>规则</th>
                      <th>市场</th>
                      <th>触发条件</th>
                      <th>状态</th>
                      <th>通知</th>
                      <th>
                        <span className="sr-only">操作</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredRules.map((rule) => (
                      <RuleRow
                        key={rule.id}
                        rule={rule}
                        markets={markets}
                        cvdState={cvdState}
                        onEdit={() => openEdit(rule)}
                        onCopy={() => openCreate(rule)}
                        onToggle={() => void toggleRule(rule)}
                        changing={togglingId !== null}
                        onDelete={() => scheduleDelete(rule)}
                      />
                    ))}
                  </tbody>
                </table>
                {workspaceLoading && (
                  <p className="status-placeholder" role="status">
                    正在读取规则…
                  </p>
                )}
                {!workspaceLoading && filteredRules.length === 0 && (
                  <EmptyState
                    title="没有匹配的规则"
                    detail="调整筛选条件，或创建一条新规则。"
                    action={
                      <button
                        className="text-button"
                        onClick={() => openCreate()}
                      >
                        <Plus size={15} />
                        新建规则
                      </button>
                    }
                  />
                )}
              </div>
              <div className="panel-foot">
                <span>价格基准 · Binance USDT 线性永续</span>
                <button className="quiet-button" onClick={() => void reload()}>
                  <RefreshCw size={14} />
                  刷新数据
                </button>
              </div>
            </section>
            <footer className="page-foot">
              <ShieldCheck size={15} />
              只读公开行情，不连接交易账户或下单接口
            </footer>
          </section>
        )}
        {view === "events" && (
          <EventsPage
            events={events}
            markets={markets}
            loading={workspaceLoading || eventPageLoading}
            onPageChange={(page) => {
              eventPageRequest.current = page;
              setEventPageLoading(true);
              window.scrollTo(0, 0);
              void reload();
            }}
            onOpen={(item) => openEvent(item.id)}
            onRefresh={() => void reload()}
          />
        )}
        {view === "cvd-health" && (
          <CvdHealthPage
            state={cvdState}
            priceAvailable={(market) =>
              health.some(
                (item) =>
                  item.market_id === market &&
                  item.ws_connected &&
                  ["live", "stale"].includes(item.status),
              )
            }
            onRefresh={() => void reload()}
          />
        )}
        {view === "health" && (
          <HealthPage
            markets={markets}
            health={health}
            testBusy={testBusy}
            onTest={(mode) => void sendTest(mode)}
            onRefresh={() => void reload()}
          />
        )}
      </main>
      <nav className="mobile-nav" aria-label="移动导航">
        <NavButton
          active={view === "rules"}
          onClick={() => setView("rules")}
          icon={<LayoutDashboard size={19} />}
          label="规则"
        />
        <NavButton
          active={view === "events"}
          onClick={() => setView("events")}
          icon={<Clock3 size={19} />}
          label="事件"
        />
        <NavButton
          active={view === "health"}
          onClick={() => setView("health")}
          icon={<Activity size={19} />}
          label="行情"
        />
        <NavButton
          active={view === "cvd-health"}
          onClick={() => setView("cvd-health")}
          icon={<Database size={19} />}
          label="CVD 健康"
        />
      </nav>
      {modal === "rule" && (
        <RuleModal
          draft={draft}
          setDraft={setRuleDraft}
          markets={markets}
          cvdState={cvdState}
          supported={supported}
          editing={editing}
          busy={busy}
          error={ruleError}
          fields={ruleFields}
          conflict={conflict}
          onClose={() => {
            if (!busy) setModal(null);
          }}
          onSave={(event) => void saveRule(event)}
        />
      )}
      {eventId &&
        (selectedEvent?.id === eventId ? (
          <EventModal
            key={eventId}
            event={selectedEvent}
            markets={markets}
            onClose={closeEvent}
            refreshError={eventError}
          />
        ) : (
          <div className="modal-backdrop">
            <section
              className="event-modal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="event-modal-title"
              onKeyDown={(event) => dialogKeys(event, closeEvent)}
            >
              <header className="modal-header">
                <h2 id="event-modal-title">事件详情</h2>
                <button
                  type="button"
                  className="icon-button"
                  autoFocus
                  aria-label="关闭"
                  onClick={closeEvent}
                >
                  <X size={19} />
                </button>
              </header>
              <div className="event-modal-body">
                {eventError ? (
                  <p className="form-error" role="alert">
                    {eventError}
                  </p>
                ) : (
                  <p role="status">正在读取事件证据…</p>
                )}
              </div>
              {eventError && (
                <footer className="modal-footer">
                  <button
                    className="secondary-button"
                    onClick={() => setEventRefresh((current) => current + 1)}
                  >
                    重新读取
                  </button>
                </footer>
              )}
            </section>
          </div>
        ))}
      {(toast || pendingDeletes.length > 0) && (
        <div className="toast-stack">
          {toast && (
            <div className="toast" role="status">
              <Check size={16} />
              {toast}
            </div>
          )}
          {pendingDeletes.map(({ id, name, deadline, sending }) => (
            <div className="toast undo-toast" key={id}>
              <span className="undo-toast-copy" role="status">
                <strong>{name}</strong>
                {sending ? (
                  <span>正在删除…</span>
                ) : (
                  <DeleteCountdown deadline={deadline} />
                )}
              </span>
              {!sending && (
                <button
                  type="button"
                  aria-label={`撤回删除 ${name}`}
                  onClick={() => undoDelete(id)}
                >
                  撤回
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function DeleteCountdown({ deadline }: { deadline: number }) {
  const [seconds, setSeconds] = useState(() => secondsUntil(deadline));

  useEffect(() => {
    const timer = window.setInterval(
      () => setSeconds(secondsUntil(deadline)),
      1000,
    );
    return () => window.clearInterval(timer);
  }, [deadline]);

  return (
    <span role="timer" aria-live="off">
      剩余{" "}
      <time className="undo-countdown" dateTime={`PT${seconds}S`}>
        {seconds}
      </time>{" "}
      秒
    </span>
  );
}

function secondsUntil(deadline: number) {
  return Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
}

function MobileAccount({
  username,
  loggingOut,
  onLogout,
}: {
  username: string;
  loggingOut: boolean;
  onLogout: () => void;
}) {
  const [open, setOpen] = useState(false);
  const accountRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (!accountRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", handlePointerDown);
    return () => document.removeEventListener("pointerdown", handlePointerDown);
  }, [open]);

  return (
    <div
      ref={accountRef}
      className="mobile-account"
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          setOpen(false);
          buttonRef.current?.focus();
        }
      }}
    >
      <button
        ref={buttonRef}
        type="button"
        className="icon-button mobile-account-button"
        aria-label="账号选项"
        aria-expanded={open}
        aria-controls="mobile-account-panel"
        onClick={() => setOpen(!open)}
      >
        <span className="avatar" aria-hidden="true">
          {Array.from(username)[0]?.toUpperCase()}
        </span>
      </button>
      <div
        id="mobile-account-panel"
        className="mobile-account-panel"
        hidden={!open}
      >
        <strong>{username}</strong>
        <button type="button" disabled={loggingOut} onClick={onLogout}>
          <LogOut size={17} />
          {loggingOut ? "正在退出…" : "退出登录"}
        </button>
      </div>
    </div>
  );
}

function NavButton({
  active,
  onClick,
  icon,
  label,
  count,
}: {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
  count?: number;
}) {
  return (
    <button
      className={`nav-item${active ? " active" : ""}`}
      onClick={onClick}
      aria-current={active ? "page" : undefined}
    >
      <span className="nav-icon">{icon}</span>
      <span>{label}</span>
      {count !== undefined && <span className="nav-count">{count}</span>}
    </button>
  );
}
function Login({
  onLogin,
  returningToEvent,
}: {
  onLogin: (session: Session) => void;
  returningToEvent: boolean;
}) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const value = await request<Session>("/session", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      onLogin(value);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "登录失败");
    } finally {
      setBusy(false);
    }
  };
  return (
    <main className="login-page">
      <div className="login-brand">
        <span className="brand-mark">
          <Activity size={20} />
        </span>
        行情预警工作台
      </div>
      <section className="login-card">
        <div className="login-icon">
          <ShieldCheck size={23} />
        </div>
        <h1>登录工作台</h1>
        <p>
          {returningToEvent
            ? "登录后将打开通知对应的事件。"
            : "登录后管理规则并查看行情状态。"}
        </p>
        <form onSubmit={(event) => void submit(event)}>
          <label className="form-field">
            用户名
            <input
              autoComplete="username"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              required
            />
          </label>
          <label className="form-field">
            密码
            <input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              required
            />
          </label>
          {error && (
            <div className="form-error" role="alert">
              {error}
            </div>
          )}
          <button className="primary-button login-submit" disabled={busy}>
            {busy ? "正在登录…" : "登录"}
            <ArrowRight size={17} />
          </button>
        </form>
      </section>
      <div className="login-caption">
        <Wifi size={15} />
        安全连接 · Binance USDT 永续
      </div>
    </main>
  );
}
function MarketStrip({
  markets,
  health,
  prices,
}: {
  markets: Market[];
  health: Health[];
  prices: LatestPrice[];
}) {
  const preferred = quoteMarkets(markets);
  return (
    <section className="market-strip">
      <div className="strip-head">
        <span>行情概览</span>
        <span className="source-name">
          <span className="pulse-dot" />
          Binance USDT 永续
        </span>
      </div>
      <div className="quote-grid">
        {preferred.map((market) => {
          const quote = prices.find((item) => item.market_id === market.id);
          return (
            <div className="quote" key={market.id}>
              <Coin coin={market.coin} />
              <div className="quote-main">
                <strong>{market.symbol}</strong>
                <span>最新成交价</span>
              </div>
              <div className="quote-price">
                <strong>
                  {quote?.price == null ? "—" : numberLabel(quote.price)}
                </strong>
                <span
                  className={`mini-status ${quote?.status === "live" ? "live" : "warning"}`}
                  title={quote?.reason ?? market.reason ?? undefined}
                >
                  <i />
                  {quote ? statusLabel(quote.status) : "暂无报价"}
                </span>
              </div>
            </div>
          );
        })}
        {preferred.length === 0 && (
          <div className="quote-placeholder">等待盘口目录加载</div>
        )}
        <div className="strip-action">
          <Activity size={18} />
          <div>
            <strong>
              {health.filter((item) => item.status === "live").length}{" "}
              个盘口实时
            </strong>
            <span>{markets.length} 个候选盘口</span>
          </div>
        </div>
      </div>
    </section>
  );
}
const coinIcons: Partial<Record<string, string>> = {
  BTC: new URL("./assets/coins/btc.svg", import.meta.url).href,
  ETH: new URL("./assets/coins/eth.svg", import.meta.url).href,
  DOGE: new URL("./assets/coins/doge.svg", import.meta.url).href,
  SOL: new URL("./assets/coins/sol.svg", import.meta.url).href,
  BNB: new URL("./assets/coins/bnb.svg", import.meta.url).href,
};

function Coin({ coin }: { coin: string }) {
  const icon = coinIcons[coin];
  return (
    <span className={`coin-badge ${coin.toLowerCase()}`} aria-hidden="true">
      {icon ? <img src={icon} alt="" /> : coin.slice(0, 1)}
    </span>
  );
}
function FilterSelect({
  value,
  label,
  options,
  onChange,
}: {
  value: string;
  label: string;
  options: [string, string][];
  onChange: (value: string) => void;
}) {
  return (
    <label className="select-wrap">
      <span className="sr-only">{label}</span>
      <select
        aria-label={label}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        {options.map(([option, text]) => (
          <option value={option} key={option}>
            {text}
          </option>
        ))}
      </select>
      <ChevronDown size={14} />
    </label>
  );
}
function ruleConditionLabel({ type, parameters }: Rule) {
  if (type === "cvd_divergence")
    return `${parameters.interval} · ${directionNames[parameters.direction]}`;
  if (type === "price_level") {
    if (parameters.direction === "enter_range") {
      return `进入 ${numberLabel(String(parameters.lower))}–${numberLabel(String(parameters.upper))}`;
    }
    return `${directionLabel(parameters.direction)} ${numberLabel(String(parameters.target_price))}`;
  }
  const thresholds = [];
  if (parameters.up_pct) thresholds.push(`涨幅 ≥ ${parameters.up_pct}%`);
  if (parameters.down_pct) thresholds.push(`跌幅 ≥ ${parameters.down_pct}%`);
  return `${parameters.window_seconds} 秒内 ${thresholds.join(" / ")}`;
}

function RuleRow({
  rule,
  markets,
  cvdState,
  onEdit,
  onCopy,
  onToggle,
  changing,
  onDelete,
}: {
  rule: Rule;
  markets: Market[];
  cvdState: CvdStatusState;
  onEdit: () => void;
  onCopy: () => void;
  onToggle: () => void;
  changing: boolean;
  onDelete: () => void;
}) {
  const coin = coinOf(rule.market_id, markets);
  const isCvd = rule.type === "cvd_divergence";
  const cannotResume =
    isCvd &&
    rule.lifecycle === "paused" &&
    (cvdState.snapshot?.mode === "off" ||
      cvdState.snapshot?.items.some(
        (item) =>
          item.market_id === rule.market_id &&
          item.interval === rule.parameters.interval &&
          (!item.supported ||
            !item.directions.includes(rule.parameters.direction)),
      ));
  const status =
    rule.lifecycle === "active" ? rule.monitor_status : rule.lifecycle;
  return (
    <tr className={isCvd ? "cvd-rule-row" : undefined}>
      <td>
        <div className="rule-name">
          <span className="type-mark">
            {rule.type === "price_level" ? (
              <SlidersHorizontal size={15} />
            ) : (
              <Activity size={15} />
            )}
          </span>
          <div>
            <strong>{rule.name}</strong>
            <span>
              {isCvd
                ? "CVD 背离"
                : rule.type === "price_level"
                  ? "到价提醒"
                  : "急涨急跌"}
            </span>
          </div>
        </div>
      </td>
      <td>
        <div className="market-cell">
          <Coin coin={coin} />
          <div>
            <strong>{coin}/USDT</strong>
            <span>Binance 永续</span>
          </div>
        </div>
      </td>
      <td>
        <span className="condition-text">{ruleConditionLabel(rule)}</span>
        {rule.type === "price_level" && (
          <span className="condition-frequency">
            {rule.parameters.repeat === true ? "重复提醒" : "仅提醒一次"}
          </span>
        )}
      </td>
      <td>
        {isCvd ? (
          <CvdRuleStatus
            state={cvdState}
            marketId={rule.market_id}
            parameters={rule.parameters}
            lifecycle={rule.lifecycle}
          />
        ) : (
          <StatusPill value={status} reason={rule.monitor_reason} />
        )}
      </td>
      <td>
        <span className={`delivery-mode ${rule.delivery_mode}`}>
          <Bell size={14} />
          {rule.delivery_mode === "ring" ? "响铃" : "普通"}
        </span>
      </td>
      <td>
        <div className="row-actions">
          <button
            className="icon-button"
            title="编辑规则"
            aria-label={`编辑 ${rule.name}`}
            disabled={changing || rule.lifecycle === "completed"}
            onClick={onEdit}
          >
            <Settings2 size={16} />
          </button>
          <button
            className="icon-button"
            title="复制新建"
            aria-label={`复制 ${rule.name}`}
            onClick={onCopy}
          >
            <Copy size={16} />
          </button>
          {rule.lifecycle !== "completed" && (
            <button
              className="icon-button"
              title={rule.lifecycle === "active" ? "暂停规则" : "恢复规则"}
              aria-label={
                rule.lifecycle === "active"
                  ? `暂停 ${rule.name}`
                  : `恢复 ${rule.name}`
              }
              onClick={onToggle}
              disabled={changing || cannotResume}
            >
              {rule.lifecycle === "active" ? (
                <span className="pause-glyph">Ⅱ</span>
              ) : (
                <ArrowRight size={16} />
              )}
            </button>
          )}
          <button
            type="button"
            className="icon-button delete-rule-button"
            title="删除规则"
            aria-label={`删除 ${rule.name}`}
            onClick={onDelete}
            disabled={changing}
          >
            <Trash2 size={16} />
          </button>
        </div>
      </td>
    </tr>
  );
}
function StatusPill({
  value,
  reason,
}: {
  value: string;
  reason?: string | null;
}) {
  const kind = ["active", "live", "monitoring"].includes(value)
    ? "success"
    : ["paused", "stale", "warming_up", "cooling"].includes(value)
      ? "warning"
      : ["completed"].includes(value)
        ? "neutral"
        : "danger";
  return (
    <span className={`status-pill ${kind}`} title={reason ?? undefined}>
      <i />
      {statusLabel(value)}
    </span>
  );
}

function EmptyState({
  title,
  detail,
  action,
}: {
  title: string;
  detail: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="empty-state">
      <div className="empty-icon">
        <Search size={19} />
      </div>
      <strong>{title}</strong>
      <span>{detail}</span>
      {action}
    </div>
  );
}
function EventsPage({
  events: { items, page, total, limit },
  markets,
  loading,
  onPageChange,
  onOpen,
  onRefresh,
}: {
  events: Page<Event>;
  markets: Market[];
  loading: boolean;
  onPageChange: (page: number) => void;
  onOpen: (event: Event) => void;
  onRefresh: () => void;
}) {
  const last = Math.max(1, Math.ceil(total / limit));
  return (
    <section className="page-wrap">
      <div className="page-heading">
        <div>
          <div className="heading-line">
            <h1>触发事件</h1>
            <span className="count-badge">{total}</span>
          </div>
          <p>查看触发证据与通知投递状态。</p>
        </div>
        <button className="secondary-button" onClick={onRefresh}>
          <RefreshCw size={16} />
          刷新事件
        </button>
      </div>
      <section className="content-panel">
        <div className="panel-heading">
          <div>
            <h2>事件记录</h2>
            <span className="result-count">按发生时间倒序</span>
          </div>
        </div>
        {loading ? (
          <p className="status-placeholder" role="status">
            正在读取事件…
          </p>
        ) : items.length ? (
          <div className="event-list">
            {items.map((item) => (
              <button
                className="event-row"
                key={item.id}
                onClick={() => onOpen(item)}
              >
                <span
                  className={`event-symbol ${item.kind === "notification_test" ? "test" : ""}`}
                >
                  {item.kind === "notification_test" ? (
                    <Bell size={17} />
                  ) : (
                    <Activity size={17} />
                  )}
                </span>
                <span className="event-main">
                  <strong>{item.title}</strong>
                  <span>
                    {item.kind === "notification_test"
                      ? "通知测试"
                      : `${coinOf(item.market_id ?? "", markets)} · 行情触发`}
                  </span>
                </span>
                <span className="event-time">{date(item.occurred_at)}</span>
                <StatusPill value={item.delivery.status} />
                <ChevronRight size={17} className="event-chevron" />
              </button>
            ))}
          </div>
        ) : (
          <EmptyState
            title="还没有触发事件"
            detail="规则触发或发送通知测试后，记录会显示在这里。"
          />
        )}
        <div className="panel-foot">
          <span>{total} 条事件</span>
          {last > 1 ? (
            <nav className="event-pagination" aria-label="事件分页">
              <button
                type="button"
                className="quiet-button"
                disabled={loading || page === 1}
                onClick={() => onPageChange(page - 1)}
              >
                上一页
              </button>
              <span>
                {page} / {last}
              </span>
              <button
                type="button"
                className="quiet-button"
                disabled={loading || page === last}
                onClick={() => onPageChange(page + 1)}
              >
                下一页
              </button>
            </nav>
          ) : (
            <span>通知状态每 15 秒更新</span>
          )}
        </div>
      </section>
    </section>
  );
}
function HealthPage({
  markets,
  health,
  testBusy,
  onTest,
  onRefresh,
}: {
  markets: Market[];
  health: Health[];
  testBusy: string;
  onTest: (mode: "normal" | "ring" | "email") => void;
  onRefresh: () => void;
}) {
  return (
    <section className="page-wrap">
      <div className="page-heading">
        <div>
          <div className="heading-line">
            <h1>行情与通知</h1>
            <span className="live-label">
              <i />
              运行状态
            </span>
          </div>
          <p>检查盘口连接、最后成交时间，并测试通知通道。</p>
        </div>
        <button className="secondary-button" onClick={onRefresh}>
          <RefreshCw size={16} />
          刷新状态
        </button>
      </div>
      <div className="health-summary">
        <div className="health-summary-icon">
          <Activity size={19} />
        </div>
        <div>
          <strong>
            {health.filter((item) => item.ws_connected).length
              ? "行情链路已连接"
              : "等待行情连接"}
          </strong>
          <span>WebSocket 心跳与各盘口成交状态分别显示</span>
        </div>
        <span
          className={`summary-status ${health.some((item) => item.ws_connected) ? "ok" : "idle"}`}
        >
          <i />
          {health.some((item) => item.ws_connected) ? "连接正常" : "未连接"}
        </span>
      </div>
      <section className="content-panel">
        <div className="panel-heading">
          <div>
            <h2>盘口健康</h2>
            <span className="result-count">Binance USDT 线性永续</span>
          </div>
        </div>
        <div className="health-list">
          {markets.map((market) => {
            const item = health.find((row) => row.market_id === market.id);
            return (
              <div className="health-row" key={market.id}>
                <Coin coin={market.coin} />
                <div className="health-market">
                  <strong>{market.symbol}</strong>
                  <span>最新成交价 · tick {market.tick_size ?? "—"}</span>
                </div>
                <div className="health-price">
                  <strong>
                    {money(
                      item?.last_trade?.price,
                      market.coin === "BTC" ? 1 : 2,
                    )}
                  </strong>
                  <span>{date(item?.last_trade?.traded_at)}</span>
                </div>
                <StatusPill
                  value={
                    market.availability !== "supported"
                      ? "unavailable"
                      : (item?.status ?? "disconnected")
                  }
                  reason={market.reason ?? item?.reason}
                />
                <span className="health-reason">
                  {market.availability !== "supported"
                    ? (market.reason ?? "盘口暂不可用")
                    : (item?.reason ??
                      (item?.ws_connected ? "连接正常" : "等待成交数据"))}
                </span>
              </div>
            );
          })}
          {markets.length === 0 && (
            <EmptyState
              title="盘口目录尚未加载"
              detail="请稍后刷新行情状态。"
            />
          )}
        </div>
        <div className="panel-foot">
          <span>最后刷新 {date(new Date().toISOString())}</span>
          <span>安静时段无成交不会自动判定为断线</span>
        </div>
      </section>
      <section className="content-panel test-panel">
        <div className="panel-heading">
          <div>
            <h2>测试通知</h2>
            <span className="result-count">测试将生成事件记录</span>
          </div>
        </div>
        <div className="test-options">
          <div className="test-copy">
            <span className="test-icon">
              <Bell size={17} />
            </span>
            <div>
              <strong>确认通知通道可用</strong>
              <span>发送后可在事件详情查看服务端接收状态。</span>
            </div>
          </div>
          <div className="test-actions">
            <button
              className="secondary-button"
              disabled={Boolean(testBusy)}
              onClick={() => onTest("normal")}
            >
              {testBusy === "normal" ? "发送中…" : "测试普通通知"}
            </button>
            <button
              className="secondary-button"
              disabled={Boolean(testBusy)}
              onClick={() => onTest("ring")}
            >
              {testBusy === "ring" ? "发送中…" : "测试响铃"}
            </button>
            <button
              className="secondary-button"
              disabled={Boolean(testBusy)}
              onClick={() => onTest("email")}
            >
              {testBusy === "email" ? "发送中…" : "测试邮件"}
            </button>
          </div>
        </div>
      </section>
    </section>
  );
}
function RuleModal({
  draft,
  setDraft,
  markets,
  supported,
  cvdState,
  editing,
  busy,
  error,
  fields,
  conflict,
  onClose,
  onSave,
}: {
  draft: Draft;
  setDraft: React.Dispatch<React.SetStateAction<Draft>>;
  markets: Market[];
  supported: Market[];
  cvdState: CvdStatusState;
  editing: Rule | null;
  busy: boolean;
  error: string;
  fields: Record<string, string>;
  conflict: boolean;
  onClose: () => void;
  onSave: (event: React.FormEvent) => void;
}) {
  const update = <K extends keyof Draft>(key: K, value: Draft[K]) =>
    setDraft((current) => ({ ...current, [key]: value }));
  const isCvd = draft.type === "cvd_divergence";
  const item = statusFor(cvdState, draft.market_id, draft.cvd_interval);
  const cvdChanged =
    editing?.type !== "cvd_divergence" ||
    editing.parameters.interval !== draft.cvd_interval ||
    editing.parameters.direction !== draft.cvd_direction ||
    (editing.lifecycle === "paused" && draft.enabled);
  const cvdCanSave =
    !cvdChanged ||
    (Boolean(
      item?.supported && item.directions.includes(draft.cvd_direction),
    ) &&
      cvdState.snapshot?.mode !== "off" &&
      !cvdState.error);
  const coin = coinOf(draft.market_id, markets);
  const availableCoins = markets.filter(
    (market, index, all) =>
      all.findIndex((candidate) => candidate.coin === market.coin) === index,
  );
  const generatedName = generatedRuleName(draft, markets);
  const frequency = draft.repeat ? "时提醒，可重复触发" : "时提醒一次";
  const preview = isCvd
    ? `${coin} ${draft.cvd_interval} ${directionNames[draft.cvd_direction]}。候选收盘后等待 ${waits[draft.cvd_interval]}，两根 K 线收盘并通过数据校验后确认。`
    : draft.type === "price_level"
      ? draft.direction === "enter_range"
        ? `${coin} 成交进入 ${draft.lower || "…"}–${draft.upper || "…"} USDT ${frequency}`
        : `${coin} 最新成交价${directionLabel(draft.direction)} ${draft.target_price || "…"} USDT ${frequency}`
      : `${coin} 在滚动 ${draft.window_seconds || "…"} 秒内达到设定的涨跌幅时提醒，同方向冷却 ${draft.cooldown_seconds || "0"} 秒`;
  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className={`rule-modal ${isCvd ? "cvd-editor" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="rule-modal-title"
        onKeyDown={(event) => dialogKeys(event, onClose)}
      >
        <header className="modal-header">
          <div>
            <span className="modal-kicker">
              {editing ? "规则设置" : "创建监控条件"}
            </span>
            <h2 id="rule-modal-title">{editing ? "编辑规则" : "新建规则"}</h2>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="关闭">
            <X size={19} />
          </button>
        </header>
        <form onSubmit={onSave}>
          <fieldset className="modal-body modal-fields" disabled={busy}>
            {conflict && editing && (
              <div className="cvd-notice cvd-warning" role="alert">
                规则已更新到 v{editing.version}
                。已保留你修改的字段，其余字段已刷新。请核对后确认保存。
              </div>
            )}
            <div className="form-grid">
              <label className="form-field">
                币种
                <select
                  autoFocus
                  value={coin}
                  onChange={(event) => {
                    const market = availableCoins.find(
                      (candidate) => candidate.coin === event.target.value,
                    );
                    if (market) update("market_id", market.id);
                  }}
                  disabled={Boolean(editing)}
                  required
                >
                  {availableCoins.map((market) => (
                    <option
                      key={market.id}
                      value={market.coin}
                      disabled={!isCvd && market.availability !== "supported"}
                    >
                      {isCvd
                        ? `${market.coin} · Binance 永续`
                        : `${market.coin} · ${market.availability === "supported" ? "可用" : (market.reason ?? "不可用")}`}
                    </option>
                  ))}
                </select>
              </label>
              <label className="form-field">
                规则类型
                <select
                  value={draft.type}
                  onChange={(event) => {
                    const type = event.target.value as Draft["type"];
                    const market = markets.find(
                      (candidate) => candidate.id === draft.market_id,
                    );
                    if (
                      type !== "cvd_divergence" &&
                      market?.availability !== "supported"
                    ) {
                      setDraft((current) => ({
                        ...current,
                        type,
                        market_id: supported[0]?.id ?? "",
                      }));
                    } else update("type", type);
                  }}
                  disabled={Boolean(editing)}
                >
                  <option value="price_level">到价提醒</option>
                  <option value="price_move">急涨急跌</option>
                  <option value="cvd_divergence">CVD 背离</option>
                </select>
              </label>
            </div>
            {isCvd ? (
              <CvdRuleFields
                value={draft}
                cvdState={cvdState}
                generatedName={generatedName}
                fields={fields}
                onChange={(changes) =>
                  setDraft((current) => ({ ...current, ...changes }))
                }
              />
            ) : (
              <div className="generated-name">
                <span>自动生成的规则名称</span>
                <strong>{generatedName}</strong>
              </div>
            )}
            {draft.type === "price_level" ? (
              <>
                <fieldset className="form-group">
                  <legend>触发方式</legend>
                  <div className="choice-row direction-choices">
                    <Choice
                      selected={draft.direction === "up"}
                      onClick={() => update("direction", "up")}
                      icon={<TrendingUp size={17} />}
                      label="向上穿越"
                    />
                    <Choice
                      selected={draft.direction === "down"}
                      onClick={() => update("direction", "down")}
                      icon={<TrendingDown size={17} />}
                      label="向下穿越"
                    />
                    <Choice
                      selected={draft.direction === "any"}
                      onClick={() => update("direction", "any")}
                      icon={<Activity size={17} />}
                      label="双向穿越"
                    />
                    <Choice
                      selected={draft.direction === "enter_range"}
                      onClick={() => update("direction", "enter_range")}
                      icon={<SlidersHorizontal size={17} />}
                      label="进入区间"
                    />
                  </div>
                </fieldset>
                {draft.direction === "enter_range" ? (
                  <div className="form-grid">
                    <label className="form-field">
                      区间下限（USDT）
                      <input
                        inputMode="decimal"
                        value={draft.lower}
                        onChange={(event) =>
                          update("lower", event.target.value)
                        }
                        placeholder="97000"
                        required
                      />
                    </label>
                    <label className="form-field">
                      区间上限（USDT）
                      <input
                        inputMode="decimal"
                        value={draft.upper}
                        onChange={(event) =>
                          update("upper", event.target.value)
                        }
                        placeholder="98000"
                        required
                      />
                    </label>
                  </div>
                ) : (
                  <label className="form-field">
                    目标价格（USDT）
                    <input
                      inputMode="decimal"
                      value={draft.target_price}
                      onChange={(event) =>
                        update("target_price", event.target.value)
                      }
                      placeholder={coin === "BTC" ? "100000" : "3500"}
                      required
                    />
                    <span className="field-hint">
                      价格需符合该盘口最小变动单位{" "}
                      {markets.find((item) => item.id === draft.market_id)
                        ?.tick_size ?? "—"}
                    </span>
                  </label>
                )}
                {draft.direction === "enter_range" && (
                  <label className="check-field">
                    <input
                      type="checkbox"
                      checked={draft.notify_if_inside_on_enable}
                      onChange={(event) =>
                        update(
                          "notify_if_inside_on_enable",
                          event.target.checked,
                        )
                      }
                    />
                    <span>
                      <strong>启用时已在区间内也提醒</strong>
                      <small>仅在创建或重新启用时检查一次</small>
                    </span>
                  </label>
                )}
                <label className="check-field">
                  <input
                    type="checkbox"
                    checked={draft.repeat}
                    onChange={(event) => update("repeat", event.target.checked)}
                    aria-describedby="repeat-rule-hint"
                  />
                  <span>
                    <strong>重复提醒</strong>
                    <small id="repeat-rule-hint">
                      {draft.direction === "enter_range"
                        ? "离开区间后再次进入时提醒。关闭时只提醒一次。"
                        : "每次重新满足穿越条件时提醒。关闭时只提醒一次。"}
                    </small>
                  </span>
                </label>
              </>
            ) : draft.type === "price_move" ? (
              <>
                <div className="form-grid">
                  <label className="form-field">
                    滚动窗口（秒）
                    <input
                      type="number"
                      min="60"
                      max="3600"
                      step="1"
                      value={draft.window_seconds}
                      onChange={(event) =>
                        update("window_seconds", event.target.value)
                      }
                      required
                    />
                  </label>
                  <label className="form-field">
                    同方向冷却（秒）
                    <input
                      type="number"
                      min="0"
                      max="3600"
                      step="1"
                      value={draft.cooldown_seconds}
                      onChange={(event) =>
                        update("cooldown_seconds", event.target.value)
                      }
                      required
                    />
                  </label>
                </div>
                <div className="form-grid">
                  <label className="form-field">
                    急涨阈值（%）
                    <input
                      inputMode="decimal"
                      value={draft.up_pct}
                      onChange={(event) => update("up_pct", event.target.value)}
                      placeholder="可选，例如 2"
                    />
                  </label>
                  <label className="form-field">
                    急跌阈值（%）
                    <input
                      inputMode="decimal"
                      value={draft.down_pct}
                      onChange={(event) =>
                        update("down_pct", event.target.value)
                      }
                      placeholder="可选，例如 2"
                    />
                  </label>
                </div>
                <span className="field-hint">
                  至少设置一个方向。按滚动窗口内的最低价和最高价计算涨跌幅。
                </span>
              </>
            ) : null}
            <fieldset className="form-group">
              <legend>通知方式</legend>
              <div className="choice-row mode-choices">
                <Choice
                  selected={draft.delivery_mode === "normal"}
                  onClick={() => update("delivery_mode", "normal")}
                  icon={<Bell size={17} />}
                  label="普通通知"
                />
                <Choice
                  selected={draft.delivery_mode === "ring"}
                  onClick={() => update("delivery_mode", "ring")}
                  icon={<Activity size={17} />}
                  label="响铃约 30 秒"
                />
              </div>
            </fieldset>
            <div className="natural-preview">
              <span>{isCvd ? "预计确认等待" : "提醒条件"}</span>
              <p>{preview}</p>
            </div>
            {!isCvd && supported.length === 0 && (
              <div className="form-error">
                当前没有可配置的盘口，请先检查行情健康状态。
              </div>
            )}
            {error && (
              <div className="form-error" role="alert">
                <p>{error}</p>
                {Object.keys(fields).length > 0 && (
                  <p>
                    请检查{" "}
                    {Object.keys(fields)
                      .map((field) => fieldNames[field] ?? field)
                      .join("、")}
                    。
                  </p>
                )}
              </div>
            )}
          </fieldset>
          <footer className="modal-footer">
            <button
              type="button"
              className="secondary-button"
              disabled={busy}
              onClick={onClose}
            >
              取消
            </button>
            <button
              className="primary-button"
              disabled={busy || (isCvd ? !cvdCanSave : supported.length === 0)}
            >
              {busy
                ? "保存中…"
                : conflict
                  ? "确认并保存"
                  : editing
                    ? "保存修改"
                    : "创建规则"}
            </button>
          </footer>
        </form>
      </section>
    </div>
  );
}
function Choice({
  selected,
  onClick,
  icon,
  label,
}: {
  selected: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <button
      type="button"
      className={`choice${selected ? " selected" : ""}`}
      aria-pressed={selected}
      onClick={onClick}
    >
      {icon}
      <span>{label}</span>
      {selected && <Check className="choice-check" size={15} />}
    </button>
  );
}
function EventModal({
  event,
  markets,
  onClose,
  refreshError,
}: {
  event: Event;
  markets: Market[];
  onClose: () => void;
  refreshError: string;
}) {
  const cvd = event.evidence?.kind === "cvd_divergence" ? event.evidence : null;
  const evidence =
    event.evidence?.kind === "price_level" ||
    event.evidence?.kind === "price_move"
      ? event.evidence
      : null;
  const snapshot = event.rule_snapshot;
  return (
    <div
      className="modal-backdrop"
      onMouseDown={(cause) => {
        if (cause.target === cause.currentTarget) onClose();
      }}
    >
      <section
        className={`event-modal ${cvd ? "cvd-event-modal" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="event-modal-title"
        onKeyDown={(keyboardEvent) => dialogKeys(keyboardEvent, onClose)}
      >
        <header className="modal-header">
          <div>
            <span className="modal-kicker">
              {cvd
                ? "CVD 背离证据"
                : `${event.kind === "notification_test" ? "通知测试" : "行情触发"} · ${date(event.occurred_at)}`}
            </span>
            <h2 id="event-modal-title">{event.title}</h2>
          </div>
          <button
            className="icon-button"
            autoFocus
            onClick={onClose}
            aria-label="关闭"
          >
            <X size={19} />
          </button>
        </header>
        <div className="event-modal-body">
          {refreshError && (
            <p className="form-error" role="alert">
              更新事件失败 · {refreshError}
            </p>
          )}
          {cvd ? (
            <CvdEvidence evidence={cvd} revised={event.data_revised} />
          ) : (
            <section className="detail-section">
              <h3>触发证据</h3>
              {event.kind === "notification_test" ? (
                <p className="detail-muted">
                  该事件由测试通知请求产生，没有行情触发证据。
                </p>
              ) : evidence?.kind === "price_move" ? (
                <div className="evidence-grid">
                  <Evidence
                    label="滚动基准"
                    value={money(
                      (
                        evidence.reference as
                          | Record<string, unknown>
                          | undefined
                      )?.price,
                    )}
                  />
                  <Evidence
                    label="触发成交"
                    value={money(
                      (evidence.current as Record<string, unknown> | undefined)
                        ?.price,
                    )}
                  />
                  <Evidence
                    label="观察涨跌幅"
                    value={`${evidence.direction === "down" ? "−" : "+"}${money(evidence.observed_pct, 2)}%`}
                  />
                  <Evidence
                    label="滚动窗口"
                    value={`${evidence.window_seconds} 秒`}
                  />
                </div>
              ) : evidence ? (
                <div className="evidence-grid">
                  <Evidence
                    label="前一笔成交"
                    value={money(
                      (
                        evidence.previous as
                          | Record<string, unknown>
                          | null
                          | undefined
                      )?.price,
                    )}
                  />
                  <Evidence
                    label="触发成交"
                    value={money(
                      (evidence.current as Record<string, unknown> | undefined)
                        ?.price,
                    )}
                  />
                  <Evidence
                    label="触发方向"
                    value={directionLabel(evidence.direction)}
                  />
                  <Evidence
                    label="成交时间"
                    value={date(
                      String(
                        (
                          evidence.current as
                            | Record<string, unknown>
                            | undefined
                        )?.traded_at ?? "",
                      ),
                    )}
                  />
                </div>
              ) : (
                <p className="detail-muted">此事件没有触发证据。</p>
              )}
            </section>
          )}
          <section className="detail-section">
            <h3>规则快照</h3>
            {snapshot ? (
              <div className="snapshot-card">
                <div>
                  <span>规则名称</span>
                  <strong>{String(snapshot.name ?? "—")}</strong>
                </div>
                <div>
                  <span>盘口</span>
                  <strong>
                    {coinOf(String(snapshot.market_id ?? ""), markets)}/USDT
                  </strong>
                </div>
                <div>
                  <span>版本</span>
                  <strong>v{String(snapshot.version ?? "—")}</strong>
                </div>
                <div>
                  <span>通知方式</span>
                  <strong>
                    {snapshot.delivery_mode === "ring"
                      ? "响铃通知"
                      : "普通通知"}
                  </strong>
                </div>
                {snapshot.type === "price_level" && (
                  <div>
                    <span>提醒频率</span>
                    <strong>
                      {snapshot.parameters.repeat === true
                        ? "重复提醒"
                        : "仅提醒一次"}
                    </strong>
                  </div>
                )}
                <div className="snapshot-condition">
                  <span>触发配置</span>
                  <strong>
                    {snapshot.type === "cvd_divergence"
                      ? `${snapshot.parameters.interval} · ${directionNames[snapshot.parameters.direction]}`
                      : JSON.stringify(snapshot.parameters)}
                  </strong>
                </div>
              </div>
            ) : (
              <p className="detail-muted">测试通知不关联规则和盘口。</p>
            )}
          </section>
          <section className="detail-section">
            <h3>通知投递</h3>
            <div className="delivery-card">
              <div className="delivery-top">
                <StatusPill value={event.delivery.status} />
                <span>{event.delivery.attempt_count} 次尝试</span>
              </div>
              <div className="delivery-grid">
                <div>
                  <span>最终渠道</span>
                  <strong>
                    {event.delivery.final_channel === "bark"
                      ? "Bark"
                      : event.delivery.final_channel === "email"
                        ? "邮件"
                        : "—"}
                  </strong>
                </div>
                <div>
                  <span>邮件兜底</span>
                  <strong>
                    {event.delivery.fallback_triggered ? "已触发" : "未触发"}
                  </strong>
                </div>
                <div>
                  <span>最近尝试</span>
                  <strong>{date(event.delivery.last_attempt_at)}</strong>
                </div>
                <div>
                  <span>渠道接收</span>
                  <strong>{date(event.delivery.accepted_at)}</strong>
                </div>
              </div>
              {event.delivery.error_code && (
                <div className="delivery-error">
                  错误代码：{event.delivery.error_code}
                </div>
              )}
            </div>
            <p className="delivery-note">
              渠道已接收表示服务方接受请求，不代表手机或邮箱已实际收到。
            </p>
          </section>
          <div className="event-id-line">
            事件编号 <code>{event.id}</code>
            <button
              className="text-button"
              onClick={() => {
                void navigator.clipboard?.writeText(event.id);
              }}
            >
              <Copy size={14} />
              复制编号
            </button>
          </div>
        </div>
        <footer className="modal-footer">
          {!cvd && (
            <button className="secondary-button" onClick={onClose}>
              返回工作台
            </button>
          )}
          <button className="primary-button" onClick={onClose}>
            {cvd ? "返回事件" : "完成查看"}
          </button>
        </footer>
      </section>
    </div>
  );
}
function Evidence({ label, value }: { label: string; value: string }) {
  return (
    <div className="evidence-item">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

export default App;
