export const coverageId = "bn_okx_bybit_usdt_perp_coin_v1";
export const intervals = ["15m", "1h", "4h"] as const;
export type Interval = (typeof intervals)[number];
export type Side = "bottom" | "top";
export type Direction = Side | "both";
export type Asset = "BTC" | "ETH" | "SOL" | "DOGE" | "BNB";
type Timestamp = string;
type Decimal = string;
type Trio<T> = [
  T & { venue: "binance" },
  T & { venue: "okx" },
  T & { venue: "bybit" },
];

export type CvdParameters = {
  interval: Interval;
  direction: Direction;
  coverage_id: typeof coverageId;
};

export type Candidate = {
  direction: Side;
  a_close_at: Timestamp;
  b_close_at: Timestamp;
  right_bars: 0 | 1;
  expected_confirmation_at: Timestamp;
};

type SourceBackfill = {
  verified_15m_bars: number;
  expected_15m_bars: number;
  percent: number;
  window_start_at: Timestamp;
  window_end_at: Timestamp;
};

type Source = {
  instrument_id: string;
  source_method: "rest" | "ws" | "ws_rest" | "archive" | null;
  stream_status: "connecting" | "live" | "disconnected" | "overloaded" | null;
  last_trade_at: Timestamp | null;
  quality: "pending" | "verified" | "gap" | "disputed";
  last_verified_end: Timestamp | null;
  gap_start: Timestamp | null;
  reason: string | null;
  backfill: SourceBackfill | null;
};

export type CvdStatus = {
  market_id: string;
  interval: Interval;
  coverage_id: typeof coverageId;
  asset: Asset;
  unit: "coin";
  supported: boolean;
  directions: Direction[];
  status: "warming_up" | "monitoring" | "data_unavailable";
  reason: string | null;
  continuous_bars: number;
  last_verified_end: Timestamp | null;
  next_close_at: Timestamp | null;
  retry_at: Timestamp | null;
  sources: Trio<Source>;
  candidates: Candidate[];
};

export type CvdStatusResponse = {
  as_of: Timestamp;
  mode: "off" | "observe" | "live";
  items: CvdStatus[];
};

export type CvdStatusState = {
  snapshot: CvdStatusResponse | null;
  error: string | null;
};

type Pivot = { close_at: Timestamp; price: Decimal; cvd_qty: Decimal };
export type ChartBar = {
  close_at: Timestamp;
  high: Decimal;
  low: Decimal;
  cvd_qty: Decimal;
};

export type CvdEvidence = {
  kind: "cvd_divergence";
  algorithm: "pivot_2_2_v1";
  interval: Interval;
  direction: Side;
  coverage_id: typeof coverageId;
  asset: Asset;
  unit: "coin";
  a: Pivot;
  b: Pivot;
  distance_bars: number;
  confirmed_at: Timestamp;
  verified_at: Timestamp;
  baseline_at: Timestamp;
  delta_qty: Decimal;
  contributions: Trio<{ instrument_id: string; delta_qty: Decimal }>;
  bars: ChartBar[];
  revision_key: string;
};
