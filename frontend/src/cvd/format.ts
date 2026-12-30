import type { CvdStatus, CvdStatusState, Direction, Interval } from "./types";

export const directions: Direction[] = ["bottom", "top", "both"];
export const directionNames: Record<Direction, string> = {
  bottom: "底背离",
  top: "顶背离",
  both: "双向背离",
};
export const waits: Record<Interval, string> = {
  "15m": "30 分钟",
  "1h": "2 小时",
  "4h": "8 小时",
};
export const venueNames = { binance: "Binance", okx: "OKX", bybit: "Bybit" };

export function statusFor(
  state: CvdStatusState,
  market: string,
  interval: Interval,
) {
  return state.snapshot?.items.find(
    (item) => item.market_id === market && item.interval === interval,
  );
}

export function cvdStateLabel(
  state: CvdStatusState,
  item: CvdStatus | undefined,
) {
  if (state.error) return state.snapshot ? "状态已过期" : "状态不可用";
  if (!state.snapshot) return "正在读取状态";
  if (!item?.supported || state.snapshot.mode === "off") return "未开放";
  return {
    monitoring: "监控中",
    warming_up: "预热中",
    data_unavailable: "数据异常 · 监控暂停",
  }[item.status];
}

export function verifiedCount(item: CvdStatus) {
  return item.sources.filter((source) => source.quality === "verified").length;
}

export const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
const localTime = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const fullTime = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});
export function cvdTime(
  value: string | null | undefined,
  utc = false,
  full = false,
) {
  if (!value) return "—";
  if (utc)
    return new Date(value)
      .toISOString()
      .slice(full ? 0 : 5, full ? 19 : 16)
      .replace("T", " ");
  return (full ? fullTime : localTime).format(new Date(value));
}

// Display every decimal place supplied in the snapshot without rounding through a float.
export function decimal(value: string, signed = false) {
  const match = /^([+-]?)(\d+)(\.\d+)?$/.exec(value);
  if (!match) return value;
  const [, sign, whole, fraction = ""] = match;
  const prefix = /[1-9]/.test(whole + fraction)
    ? sign === "-"
      ? "−"
      : signed
        ? "+"
        : ""
    : "";
  return prefix + whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + fraction;
}
