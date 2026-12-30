import { CvdModeNotice, CvdProgress } from "./CvdStatus";
import { cvdStateLabel, directionNames, directions, statusFor } from "./format";
import {
  intervals,
  type CvdStatusState,
  type Direction,
  type Interval,
} from "./types";

type CvdFields = {
  market_id: string;
  cvd_interval: Interval;
  cvd_direction: Direction;
  cvd_name: string;
  enabled: boolean;
};

export function CvdRuleFields({
  value,
  cvdState,
  generatedName,
  fields,
  onChange,
}: {
  value: CvdFields;
  cvdState: CvdStatusState;
  generatedName: string;
  fields: Record<string, string>;
  onChange: (change: Partial<CvdFields>) => void;
}) {
  const item = statusFor(cvdState, value.market_id, value.cvd_interval);
  return (
    <>
      <div className="form-grid">
        <label className="form-field">
          周期
          <select
            aria-label="周期"
            value={value.cvd_interval}
            aria-invalid={Boolean(fields["parameters.interval"])}
            onChange={(event) =>
              onChange({ cvd_interval: event.target.value as Interval })
            }
          >
            {intervals.map((interval) => {
              const option = statusFor(cvdState, value.market_id, interval);
              const blocked = cvdState.snapshot != null && !option?.supported;
              return (
                <option value={interval} key={interval} disabled={blocked}>
                  {interval}
                  {blocked ? " · 未开放" : ""}
                </option>
              );
            })}
          </select>
        </label>
        <label className="form-field">
          背离方向
          <select
            aria-label="背离方向"
            value={value.cvd_direction}
            aria-invalid={Boolean(fields["parameters.direction"])}
            onChange={(event) =>
              onChange({ cvd_direction: event.target.value as Direction })
            }
          >
            {directions.map((direction) => {
              const blocked = Boolean(
                item && !item.directions.includes(direction),
              );
              return (
                <option value={direction} key={direction} disabled={blocked}>
                  {directionNames[direction]}
                  {blocked ? " · 未开放" : ""}
                </option>
              );
            })}
          </select>
        </label>
      </div>
      <label className="form-field">
        规则名称
        <input
          aria-label="规则名称"
          value={value.cvd_name}
          maxLength={80}
          placeholder={generatedName}
          aria-invalid={Boolean(fields.name)}
          onChange={(event) => onChange({ cvd_name: event.target.value })}
        />
        <span className="field-hint">留空使用自动名称</span>
      </label>
      <div className="cvd-editor-data">
        <strong>Binance + OKX + Bybit</strong>
        <span>USDT 线性永续 · 基础币数量（Coin）</span>
        <span className="cvd-status">{cvdStateLabel(cvdState, item)}</span>
        {item && <CvdProgress item={item} />}
        {item?.reason && <span>{item.reason}</span>}
      </div>
      {item?.supported && !item.directions.includes(value.cvd_direction) && (
        <p className="form-error" role="status">
          当前周期未开放所选方向，请选择可用方向。
        </p>
      )}
      <CvdModeNotice state={cvdState} />
      <label className="check-field">
        <input
          type="checkbox"
          checked={value.enabled}
          onChange={(event) => onChange({ enabled: event.target.checked })}
        />
        <span>
          <strong>启用监控</strong>
        </span>
      </label>
    </>
  );
}
