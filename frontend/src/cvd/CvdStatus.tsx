import { useState } from "react";
import {
  Activity,
  CircleAlert,
  Clock3,
  Database,
  RefreshCw,
} from "lucide-react";
import {
  cvdStateLabel,
  cvdTime,
  directionNames,
  localZone,
  statusFor,
  venueNames,
  verifiedCount,
  waits,
} from "./format";
import {
  intervals,
  type CvdParameters,
  type CvdStatus,
  type CvdStatusState,
  type Interval,
} from "./types";

const backfillPercent = new Intl.NumberFormat("zh-CN", {
  maximumFractionDigits: 1,
});

export function CvdModeNotice({ state }: { state: CvdStatusState }) {
  if (state.error) {
    return (
      <div className="cvd-notice cvd-warning" role="status">
        <CircleAlert size={16} />
        <span>
          {state.snapshot
            ? `CVD 状态已过期 · 上次检查 ${cvdTime(state.snapshot.as_of)}`
            : "CVD 状态读取失败"}
          <small>{state.error}</small>
        </span>
      </div>
    );
  }
  if (state.snapshot?.mode === "observe") {
    return (
      <div className="cvd-notice">
        <Activity size={16} />
        仅观察，不发通知
      </div>
    );
  }
  if (state.snapshot?.mode === "off") {
    return (
      <div className="cvd-notice cvd-warning">
        <CircleAlert size={16} />
        CVD 监控已关闭
      </div>
    );
  }
  return null;
}

export function CvdProgress({ item }: { item: CvdStatus }) {
  return (
    <div className="cvd-progress">
      <strong>{verifiedCount(item)}/3 数据完整</strong>
      <span>连续历史 {item.continuous_bars}/35</span>
      {item.supported && item.status === "warming_up" && (
        <span>至少 8 根完整 K 线后开始判断</span>
      )}
    </div>
  );
}

export function CvdRuleStatus({
  state,
  marketId,
  parameters,
  lifecycle,
}: {
  state: CvdStatusState;
  marketId: string;
  parameters: CvdParameters;
  lifecycle: "active" | "paused" | "completed";
}) {
  const item = statusFor(state, marketId, parameters.interval);
  const directionAvailable = item?.directions.includes(parameters.direction);
  const monitoring =
    !state.error &&
    state.snapshot?.mode !== "off" &&
    item?.supported &&
    directionAvailable &&
    item.status === "monitoring";
  const candidates =
    lifecycle === "active" && monitoring
      ? item.candidates.filter(
          (candidate) =>
            parameters.direction === "both" ||
            candidate.direction === parameters.direction,
        )
      : [];
  const label =
    lifecycle === "paused"
      ? "已暂停"
      : lifecycle === "completed"
        ? "已完成"
        : !state.error && item?.supported && !directionAvailable
          ? "此方向未开放"
          : cvdStateLabel(state, item);

  return (
    <div className="cvd-rule-status">
      <strong
        className={`cvd-status ${monitoring && lifecycle === "active" ? "cvd-good" : ""}`}
      >
        {label}
      </strong>
      {item && <CvdProgress item={item} />}
      {!state.error && item?.reason && <span>{item.reason}</span>}
      {state.snapshot?.mode === "observe" && <span>仅观察，不发通知</span>}
      {state.snapshot && (
        <span>
          {state.error ? "上次检查" : "最近检查"}{" "}
          {cvdTime(state.snapshot.as_of)}
        </span>
      )}
      {candidates.map((candidate) => (
        <div
          className="cvd-candidate"
          key={`${candidate.direction}-${candidate.b_close_at}`}
        >
          <Clock3 size={14} />
          <span>
            候选{directionNames[candidate.direction]} · 待确认{" "}
            {candidate.right_bars}/2
            <small>
              预计 {cvdTime(candidate.expected_confirmation_at)} 确认
            </small>
          </span>
        </div>
      ))}
    </div>
  );
}

const qualityLabels = {
  pending: "等待校验",
  verified: "校验通过",
  gap: "数据缺失",
  disputed: "待复核",
};
const streamLabels = {
  connecting: "连接中",
  live: "已连接",
  disconnected: "已断开",
  overloaded: "过载",
};
const methods = {
  rest: "REST",
  ws: "WebSocket",
  ws_rest: "WebSocket + REST",
  archive: "历史归档",
};

export function CvdHealthPage({
  state,
  priceAvailable,
  onRefresh,
}: {
  state: CvdStatusState;
  priceAvailable: (market: string) => boolean;
  onRefresh: () => void;
}) {
  const [marketId, setMarketId] = useState("");
  const [interval, setInterval] = useState<Interval>("15m");
  const markets = [
    ...new Map(
      state.snapshot?.items.map((item) => [item.market_id, item.asset]),
    ).entries(),
  ];
  const market = markets.some(([id]) => id === marketId)
    ? marketId
    : markets[0]?.[0];
  const item = market ? statusFor(state, market, interval) : undefined;

  return (
    <section className="page-wrap cvd-health">
      <div className="page-heading">
        <div>
          <h1>CVD 数据健康</h1>
          <p>Binance、OKX、Bybit USDT 永续 · 基础币数量（Coin）</p>
        </div>
        <button className="secondary-button" onClick={onRefresh}>
          <RefreshCw size={16} />
          刷新状态
        </button>
      </div>
      <CvdModeNotice state={state} />
      <section className="content-panel">
        <header className="cvd-health-controls">
          <h2>收盘数据</h2>
          <div className="form-grid">
            <label className="form-field">
              币种
              <select
                value={market ?? ""}
                onChange={(event) => setMarketId(event.target.value)}
                disabled={!markets.length}
              >
                {!markets.length && <option value="">—</option>}
                {markets.map(([id, asset]) => (
                  <option value={id} key={id}>
                    {asset}
                  </option>
                ))}
              </select>
            </label>
            <label className="form-field">
              周期
              <select
                aria-label="周期"
                value={interval}
                onChange={(event) =>
                  setInterval(event.target.value as Interval)
                }
              >
                {intervals.map((value) => (
                  <option key={value}>{value}</option>
                ))}
              </select>
            </label>
          </div>
        </header>
        {item ? (
          <div className="cvd-health-body">
            <div className="cvd-health-summary">
              <Database size={20} />
              <div>
                <h3>
                  {item.asset} · {cvdStateLabel(state, item)}
                </h3>
                <CvdProgress item={item} />
                {item.reason && <p>{item.reason}</p>}
                {priceAvailable(item.market_id) && (
                  <p>Binance 逐笔行情可用 · 到价提醒可运行</p>
                )}
              </div>
            </div>
            <dl className="cvd-health-times">
              <div>
                <dt>三所最近完整</dt>
                <dd>{cvdTime(item.last_verified_end)}</dd>
              </div>
              <div>
                <dt>下次收盘</dt>
                <dd>{cvdTime(item.next_close_at)}</dd>
              </div>
              <div>
                <dt>下次复查</dt>
                <dd>{cvdTime(item.retry_at)}</dd>
              </div>
              <div>
                <dt>最近检查</dt>
                <dd>{cvdTime(state.snapshot?.as_of)}</dd>
              </div>
            </dl>
            <div className="cvd-venues">
              {item.sources.map((source) => (
                <article key={source.venue} className="cvd-venue">
                  <header>
                    <div>
                      <h3>{venueNames[source.venue]}</h3>
                      <span>{source.instrument_id}</span>
                    </div>
                    <strong
                      className={`cvd-status ${source.quality === "verified" && !state.error ? "cvd-good" : ""}`}
                    >
                      {qualityLabels[source.quality]}
                    </strong>
                  </header>
                  <dl>
                    <div className="cvd-backfill-value">
                      <dt>历史回补 · 15m</dt>
                      {source.backfill ? (
                        <dd>
                          <strong>{`${backfillPercent.format(source.backfill.percent)}%（${source.backfill.verified_15m_bars}/${source.backfill.expected_15m_bars}）`}</strong>
                        </dd>
                      ) : (
                        <dd>等待统计</dd>
                      )}
                    </div>
                    {source.backfill && (
                      <div className="cvd-backfill-window">
                        <dt>统计窗口</dt>
                        <dd>
                          <time dateTime={source.backfill.window_start_at}>
                            {cvdTime(source.backfill.window_start_at)}
                          </time>
                          {" – "}
                          <time dateTime={source.backfill.window_end_at}>
                            {cvdTime(source.backfill.window_end_at)}
                          </time>
                        </dd>
                      </div>
                    )}
                    <div>
                      <dt>最近完整</dt>
                      <dd>{cvdTime(source.last_verified_end)}</dd>
                    </div>
                    {source.gap_start && (
                      <div>
                        <dt>缺口开始</dt>
                        <dd>{cvdTime(source.gap_start)}</dd>
                      </div>
                    )}
                    {source.source_method && (
                      <div>
                        <dt>数据来源</dt>
                        <dd>{methods[source.source_method]}</dd>
                      </div>
                    )}
                    {source.venue === "bybit" && (
                      <div>
                        <dt>WebSocket</dt>
                        <dd>
                          {source.stream_status
                            ? streamLabels[source.stream_status]
                            : "未报告"}
                        </dd>
                      </div>
                    )}
                    {source.last_trade_at && (
                      <div>
                        <dt>最新逐笔</dt>
                        <dd>{cvdTime(source.last_trade_at)}</dd>
                      </div>
                    )}
                  </dl>
                  {source.reason && <p>{source.reason}</p>}
                </article>
              ))}
            </div>
            <p className="cvd-caption">
              时间按 {localZone} 显示。候选收盘后再等待 {waits[interval]}确认。
            </p>
          </div>
        ) : (
          <p className="cvd-health-empty">
            {state.error
              ? "暂时无法显示 CVD 数据，请刷新重试。"
              : state.snapshot
                ? "此组合暂无数据。"
                : "正在读取 CVD 状态…"}
          </p>
        )}
      </section>
    </section>
  );
}
