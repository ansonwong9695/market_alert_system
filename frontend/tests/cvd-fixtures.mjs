export const coverage = "bn_okx_bybit_usdt_perp_coin_v1";
export const marketId = "binance:usdm:BTCUSDT";
export const at = (time) => `2026-12-30T${time}:00Z`;
const venues = ["binance", "okx", "bybit"];
const instruments = ["BTCUSDT", "BTC-USDT-SWAP", "BTCUSDT"];

export function statusFixture() {
  const windows = [
    [
      "2026-12-29T17:00:00Z",
      at("01:45"),
      35,
      [
        [35, 100],
        [35, 100],
        [28, 80],
      ],
    ],
    [
      "2026-12-28T14:00:00Z",
      at("01:00"),
      140,
      [
        [134, 95.7],
        [20, 14.3],
        [100, 71.4],
      ],
    ],
    [
      "2026-12-24T04:00:00Z",
      at("00:00"),
      560,
      [
        [560, 100],
        [0, 0],
        [449, 80.2],
      ],
    ],
  ];
  const sources = (intervalIndex) => {
    const missing = intervalIndex === 2;
    const [window_start_at, window_end_at, expected_15m_bars, samples] =
      windows[intervalIndex];
    return venues.map((venue, i) => ({
      venue,
      instrument_id: instruments[i],
      source_method: i === 2 ? "ws" : "rest",
      stream_status: i === 2 ? (missing ? "disconnected" : "live") : null,
      last_trade_at: i === 2 ? at("01:43") : null,
      quality: i === 2 && missing ? "gap" : "verified",
      last_verified_end: i === 2 && missing ? at("01:30") : at("01:45"),
      gap_start: i === 2 && missing ? at("01:30") : null,
      reason: i === 2 && missing ? "Bybit 成交数据缺失" : null,
      backfill: {
        window_start_at,
        window_end_at,
        expected_15m_bars,
        verified_15m_bars: samples[i][0],
        percent: samples[i][1],
      },
    }));
  };
  const btc = ["15m", "1h", "4h"].map((interval, i) => ({
    market_id: marketId,
    interval,
    coverage_id: coverage,
    asset: "BTC",
    unit: "coin",
    supported: true,
    directions: i === 2 ? ["bottom"] : ["bottom", "top", "both"],
    status: ["monitoring", "warming_up", "data_unavailable"][i],
    reason: i === 2 ? "Bybit 成交数据缺失" : null,
    continuous_bars: [8, 5, 0][i],
    last_verified_end: at("01:45"),
    next_close_at: at("02:00"),
    retry_at: i === 2 ? at("01:50") : null,
    sources: sources(i),
    candidates:
      i === 0
        ? [
            {
              direction: "bottom",
              a_close_at: at("00:45"),
              b_close_at: at("01:30"),
              right_bars: 1,
              expected_confirmation_at: at("02:00"),
            },
          ]
        : [],
  }));
  const other = ["ETH", "SOL", "DOGE", "BNB"].flatMap((asset) =>
    btc.map((item) => ({
      ...item,
      asset,
      market_id: `binance:usdm:${asset}USDT`,
      supported: false,
      directions: [],
      status: "data_unavailable",
      reason: "该组合尚未开放",
      continuous_bars: 0,
      last_verified_end: null,
      next_close_at: null,
      retry_at: null,
      candidates: [],
      sources: venues.map((venue, i) => ({
        venue,
        instrument_id: instruments[i].replace("BTC", asset),
        source_method: null,
        stream_status: null,
        last_trade_at: null,
        quality: "pending",
        last_verified_end: null,
        gap_start: null,
        reason: null,
        backfill: null,
      })),
    })),
  );
  return { as_of: at("01:46"), mode: "observe", items: [...btc, ...other] };
}

export const ruleFixture = {
  id: "cvd-1",
  version: 1,
  name: "BTC 15m 底背离",
  market_id: marketId,
  type: "cvd_divergence",
  parameters: { interval: "15m", direction: "bottom", coverage_id: coverage },
  delivery_mode: "normal",
  lifecycle: "active",
  monitor_status: "monitoring",
  monitor_reason: null,
  created_at: at("00:00"),
  updated_at: at("00:00"),
};

const evidence = {
  kind: "cvd_divergence",
  algorithm: "pivot_2_2_v1",
  interval: "15m",
  direction: "bottom",
  coverage_id: coverage,
  asset: "BTC",
  unit: "coin",
  a: { close_at: at("00:45"), price: "99200", cvd_qty: "-42" },
  b: { close_at: at("01:30"), price: "98730", cvd_qty: "-30" },
  distance_bars: 3,
  confirmed_at: at("02:00"),
  verified_at: at("02:00"),
  baseline_at: at("00:15"),
  delta_qty: "12",
  contributions: venues.map((venue, i) => ({
    venue,
    instrument_id: instruments[i],
    delta_qty: ["8", "5", "-1"][i],
  })),
  bars: [
    ["00:15", "99800", "99500", "0"],
    ["00:30", "99700", "99300", "-17"],
    ["00:45", "99500", "99200", "-42"],
    ["01:00", "99700", "99400", "-38"],
    ["01:15", "99500", "99100", "-39"],
    ["01:30", "99200", "98730", "-30"],
    ["01:45", "99400", "98900", "-25"],
    ["02:00", "99600", "99000", "-21"],
  ].map(([close_at, high, low, cvd_qty]) => ({
    close_at: at(close_at),
    high,
    low,
    cvd_qty,
  })),
  revision_key: "fixture-revision",
};
export const eventFixture = {
  id: "event-cvd",
  kind: "market_trigger",
  rule_id: "cvd-1",
  market_id: marketId,
  title: "BTC 15m 底背离已确认",
  occurred_at: at("02:00"),
  created_at: at("02:00"),
  evidence,
  rule_snapshot: ruleFixture,
  data_revised: false,
  delivery: {
    mode: "normal",
    final_channel: "bark",
    fallback_triggered: false,
    status: "channel_accepted",
    attempt_count: 1,
    last_attempt_at: at("02:00"),
    accepted_at: at("02:00"),
    error_code: null,
  },
};
