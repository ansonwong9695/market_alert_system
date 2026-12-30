import { useLayoutEffect, useRef, useState, type PointerEvent } from "react";
import { CheckCircle2 } from "lucide-react";
import {
  cvdTime,
  decimal,
  directionNames,
  localZone,
  venueNames,
} from "./format";
import type { CvdEvidence as Snapshot } from "./types";

const axisNumber = new Intl.NumberFormat("en-US", {
  notation: "compact",
  maximumFractionDigits: 2,
});
const plotTop = 34;
const plotBottom = 122;
const cvdTop = 165;
const cvdBottom = 244;
const chartHeight = 274;

const utcClock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "UTC",
});
const localClock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

function scale(values: number[], top: number, bottom: number) {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const padding = (max - min) * 0.1 || Math.abs(max) * 0.01 || 1;
  const lower = min - padding;
  const upper = max + padding;
  return {
    y: (value: number) =>
      bottom - ((value - lower) / (upper - lower)) * (bottom - top),
    ticks: [upper, (upper + lower) / 2, lower],
  };
}

function EvidenceChart({
  evidence,
  utc,
}: {
  evidence: Snapshot;
  utc: boolean;
}) {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const bars = evidence.bars;
  const pivotB = Date.parse(evidence.b.close_at);
  const [index, setIndex] = useState(() =>
    Math.max(
      0,
      bars.findIndex((bar) => Date.parse(bar.close_at) === pivotB),
    ),
  );

  useLayoutEffect(() => {
    const element = container.current;
    if (!element) return;
    const measure = () => setWidth(Math.max(1, element.clientWidth));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const numeric = bars.map((bar) => ({
    time: Date.parse(bar.close_at),
    high: Number(bar.high),
    low: Number(bar.low),
    cvd: Number(bar.cvd_qty),
  }));
  const timeA = Date.parse(evidence.a.close_at);
  const timeB = pivotB;
  const confirmed = Date.parse(evidence.confirmed_at);
  const priceA = Number(evidence.a.price);
  const priceB = Number(evidence.b.price);
  const cvdA = Number(evidence.a.cvd_qty);
  const cvdB = Number(evidence.b.cvd_qty);
  if (
    !numeric.length ||
    ![
      timeA,
      timeB,
      confirmed,
      priceA,
      priceB,
      cvdA,
      cvdB,
      ...numeric.flatMap(({ time, high, low, cvd }) => [time, high, low, cvd]),
    ].every(Number.isFinite)
  ) {
    return <p className="cvd-caption">此快照没有可绘制的收盘数据。</p>;
  }

  const selected = Math.min(index, bars.length - 1);
  const first = Math.min(
    timeA,
    timeB,
    confirmed,
    ...numeric.map((bar) => bar.time),
  );
  const last = Math.max(
    timeA,
    timeB,
    confirmed,
    ...numeric.map((bar) => bar.time),
  );
  const left = 51;
  const right = Math.max(left + 1, width - 18);
  const x = (time: number) =>
    left + ((time - first) / (last - first || 1)) * (right - left);
  const price = scale(
    [...numeric.flatMap((bar) => [bar.high, bar.low]), priceA, priceB],
    plotTop,
    plotBottom,
  );
  const cvd = scale(
    [...numeric.map((bar) => bar.cvd), cvdA, cvdB],
    cvdTop,
    cvdBottom,
  );
  const clock = utc ? utcClock : localClock;
  const midpoint = numeric[Math.floor(numeric.length / 2)].time;
  const ticks = Array.from(new Set([first, midpoint, last]));
  const activeBar = bars[selected];

  const inspect = (event: PointerEvent<SVGSVGElement>) => {
    const offset =
      event.clientX - event.currentTarget.getBoundingClientRect().left;
    const time = first + ((offset - left) / (right - left)) * (last - first);
    let closest = 0;
    for (let i = 1; i < numeric.length; i++) {
      if (
        Math.abs(numeric[i].time - time) <
        Math.abs(numeric[closest].time - time)
      )
        closest = i;
    }
    setIndex(closest);
  };

  return (
    <div className="cvd-chart-card">
      <div className="cvd-chart-legend">
        <span>
          <i className="cvd-legend-line pivot" />A → B 背离连线
        </span>
        <span>
          <i className="cvd-legend-line confirmation" />
          确认收盘
        </span>
      </div>
      <div ref={container} className="cvd-chart-frame">
        <svg
          className="cvd-chart"
          viewBox={`0 0 ${width} ${chartHeight}`}
          height={chartHeight}
          role="img"
          aria-label="价格高低区间与 CVD 折线，共用收盘时间轴，标注 A、B 和确认时刻"
          onPointerDown={(event) => {
            inspect(event);
            event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={(event) => {
            if (event.pointerType === "mouse" || event.buttons === 1)
              inspect(event);
          }}
        >
          <text x="12" y="18" className="cvd-axis-title">
            Binance 高低价 · USDT
          </text>
          <text x="12" y="150" className="cvd-axis-title">
            三所 CVD · {evidence.asset}
          </text>
          {[
            { axis: price, top: plotTop, bottom: plotBottom },
            { axis: cvd, top: cvdTop, bottom: cvdBottom },
          ].map(({ axis, top, bottom }) =>
            axis.ticks.map((value, i) => {
              const y = top + ((bottom - top) * i) / 2;
              return (
                <g key={y}>
                  <path
                    className="cvd-grid-line"
                    d={`M${left} ${y}H${right}`}
                  />
                  <text x={left - 7} y={y + 3} textAnchor="end">
                    {axisNumber.format(value)}
                  </text>
                </g>
              );
            }),
          )}
          <line
            className="cvd-confirmation-line"
            x1={x(confirmed)}
            x2={x(confirmed)}
            y1="27"
            y2={cvdBottom}
          />
          <line
            className="cvd-cursor"
            x1={x(numeric[selected].time)}
            x2={x(numeric[selected].time)}
            y1={plotTop}
            y2={cvdBottom}
          />
          {numeric.map((bar, i) => (
            <line
              key={bars[i].close_at}
              className={
                i === selected ? "cvd-price-range selected" : "cvd-price-range"
              }
              x1={x(bar.time)}
              x2={x(bar.time)}
              y1={price.y(bar.high)}
              y2={price.y(bar.low)}
            />
          ))}
          <polyline
            className="cvd-curve"
            points={numeric
              .map((bar) => `${x(bar.time)},${cvd.y(bar.cvd)}`)
              .join(" ")}
          />
          {[
            { axis: price, a: priceA, b: priceB, key: "price" },
            { axis: cvd, a: cvdA, b: cvdB, key: "cvd" },
          ].map(({ axis, a, b, key }) => (
            <g key={key} className="cvd-pivots">
              <line x1={x(timeA)} x2={x(timeB)} y1={axis.y(a)} y2={axis.y(b)} />
              <circle cx={x(timeA)} cy={axis.y(a)} r="3.5" />
              <circle cx={x(timeB)} cy={axis.y(b)} r="3.5" />
              <text x={x(timeA) - 7} y={axis.y(a) - 8} textAnchor="end">
                A
              </text>
              <text x={x(timeB) + 7} y={axis.y(b) - 8}>
                B
              </text>
            </g>
          ))}
          <circle
            className="cvd-selected-dot"
            cx={x(numeric[selected].time)}
            cy={cvd.y(numeric[selected].cvd)}
            r="3.5"
          />
          {ticks.map((time) => (
            <text
              key={time}
              x={x(time)}
              y="263"
              textAnchor={
                time === first ? "start" : time === last ? "end" : "middle"
              }
            >
              {clock.format(time)}
            </text>
          ))}
        </svg>
      </div>
      <div className="cvd-chart-inspect">
        <label>
          <span>查看收盘数据</span>
          <input
            type="range"
            min="0"
            max={bars.length - 1}
            value={selected}
            onChange={(event) => setIndex(Number(event.target.value))}
            aria-valuetext={cvdTime(activeBar.close_at, utc)}
          />
        </label>
        <dl>
          <div>
            <dt>收盘时间</dt>
            <dd>{cvdTime(activeBar.close_at, utc)}</dd>
          </div>
          <div>
            <dt>最低 / 最高 · USDT</dt>
            <dd>
              {decimal(activeBar.low)} / {decimal(activeBar.high)}
            </dd>
          </div>
          <div>
            <dt>CVD · {evidence.asset}</dt>
            <dd>{decimal(activeBar.cvd_qty)}</dd>
          </div>
        </dl>
      </div>
    </div>
  );
}

export function CvdEvidence({
  evidence,
  revised,
}: {
  evidence: Snapshot;
  revised?: boolean | null;
}) {
  const [utc, setUtc] = useState(false);
  return (
    <div className="cvd-event">
      <section className="cvd-event-summary" aria-label="背离摘要">
        <div className="cvd-event-meta">
          <span className="cvd-status cvd-good">
            <CheckCircle2 size={14} />
            {directionNames[evidence.direction]}已确认
          </span>
          <span>
            {evidence.asset} 永续 · {evidence.interval}
          </span>
          <button
            type="button"
            className="quiet-button cvd-zone"
            aria-pressed={utc}
            onClick={() => setUtc(!utc)}
          >
            {utc ? "切换到本地时间" : "切换到 UTC"}
          </button>
        </div>
        <div className="cvd-event-timing">
          <span>
            确认时间{" "}
            <strong>{cvdTime(evidence.confirmed_at, utc, true)}</strong>
          </span>
          <span>{utc ? "UTC" : localZone}</span>
        </div>
        <div className="cvd-event-stats">
          <div>
            <span>
              Binance{" "}
              {evidence.direction === "bottom" ? "价格低点" : "价格高点"} · USDT
            </span>
            <strong>
              {decimal(evidence.a.price)} → {decimal(evidence.b.price)}
            </strong>
          </div>
          <div>
            <span>三所 CVD 净变化 · {evidence.asset}</span>
            <strong className="cvd-net">
              {decimal(evidence.delta_qty, true)} {evidence.asset}
            </strong>
          </div>
        </div>
        {revised === true && (
          <p className="cvd-revised">
            来源数据后来有修订。以下为提醒触发时的证据快照。
          </p>
        )}
      </section>
      <section className="detail-section">
        <h3>价格与 CVD</h3>
        <EvidenceChart evidence={evidence} utc={utc} />
      </section>
      <section className="detail-section">
        <h3>A / B 波段</h3>
        <div className="cvd-pivot-cards">
          {(
            [
              ["A", evidence.a],
              ["B", evidence.b],
            ] as const
          ).map(([label, point]) => (
            <div key={label}>
              <header>
                <strong>{label} 波段</strong>
                <time dateTime={point.close_at}>
                  {cvdTime(point.close_at, utc)}
                </time>
              </header>
              <dl>
                <div>
                  <dt>价格</dt>
                  <dd>{decimal(point.price)} USDT</dd>
                </div>
                <div>
                  <dt>收盘 CVD</dt>
                  <dd>
                    {decimal(point.cvd_qty)} {evidence.asset}
                  </dd>
                </div>
              </dl>
            </div>
          ))}
        </div>
      </section>
      <section className="detail-section">
        <h3>
          分所净量贡献 <span className="cvd-caption">A 收盘后至 B 收盘</span>
        </h3>
        <div className="cvd-contributions">
          {evidence.contributions.map(({ venue, instrument_id, delta_qty }) => (
            <div key={venue}>
              <span>
                <strong>{venueNames[venue]}</strong>
                <small>{instrument_id}</small>
              </span>
              <strong>
                {decimal(delta_qty, true)} {evidence.asset}
              </strong>
            </div>
          ))}
        </div>
        <p className="cvd-caption">
          触发快照 · {evidence.contributions.length}/3 数据完整 · 校验于{" "}
          {cvdTime(evidence.verified_at, utc)}
        </p>
      </section>
      <details className="cvd-raw">
        <summary>查看原始数值</summary>
        <p className="cvd-caption">
          收盘时间为 {utc ? "UTC" : localZone}，CVD 累计基准{" "}
          {cvdTime(evidence.baseline_at, utc)}。
        </p>
        <table className="cvd-raw-table">
          <thead>
            <tr>
              <th>收盘</th>
              <th>最低 USDT</th>
              <th>最高 USDT</th>
              <th>CVD {evidence.asset}</th>
            </tr>
          </thead>
          <tbody>
            {evidence.bars.map((bar) => (
              <tr key={bar.close_at}>
                <th scope="row">{cvdTime(bar.close_at, utc)}</th>
                <td>{decimal(bar.low)}</td>
                <td>{decimal(bar.high)}</td>
                <td>{decimal(bar.cvd_qty)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}
