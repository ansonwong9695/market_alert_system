"""Public CVD types and the fixed coverage definition."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

COVERAGE = "bn_okx_bybit_usdt_perp_coin_v1"
ALGORITHM = "pivot_2_2_v1"
BAR_MS = 900_000
HISTORY_BARS = 35
INTERVALS = {"15m": 1, "1h": 4, "4h": 16}
ASSETS = ("BTC", "ETH", "SOL", "DOGE", "BNB")
VENUES = ("binance", "okx", "bybit")
Interval = Literal["15m", "1h", "4h"]
Direction = Literal["bottom", "top", "both"]
Side = Literal["bottom", "top"]
Venue = Literal["binance", "okx", "bybit"]
Asset = Literal["BTC", "ETH", "SOL", "DOGE", "BNB"]
Coverage = Literal["bn_okx_bybit_usdt_perp_coin_v1"]
Mode = Literal["off", "observe", "live"]
Quality = Literal["pending", "verified", "gap", "disputed"]
SourceMethod = Literal["rest", "ws", "ws_rest", "archive"]
StreamStatus = Literal["connecting", "live", "disconnected", "overloaded"]
Timestamp = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
DecimalText = Annotated[str, Field(pattern=r"^-?\d+(?:\.\d+)?$")]


def market_id(asset: str) -> str:
    return f"binance:usdm:{asset}USDT"


def instrument_id(asset: str, venue: str) -> str:
    return f"{asset}-USDT-SWAP" if venue == "okx" else f"{asset}USDT"


class CvdParameters(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    interval: Interval = Field(description="UTC 收盘周期")
    direction: Direction = Field(description="底背离、顶背离或双向")
    coverage_id: Coverage = Field(description="固定三所 USDT 线性永续基础币口径")


class Candidate(BaseModel):
    direction: Side
    a_close_at: Timestamp
    b_close_at: Timestamp
    right_bars: Literal[0, 1]
    expected_confirmation_at: Timestamp


class SourceBackfill(BaseModel):
    window_start_at: Timestamp = Field(description="历史统计窗口起点，UTC，含边界")
    window_end_at: Timestamp = Field(description="历史统计窗口终点，UTC，不含边界")
    verified_15m_bars: int = Field(ge=0, description="窗口内该来源已验证的 15m 根数")
    expected_15m_bars: int = Field(gt=0, description="窗口内应有的 15m 根数")
    percent: float = Field(ge=0, le=100, description="已验证根数占目标根数的百分比，保留一位小数")


class SourceStatus(BaseModel):
    instrument_id: str
    source_method: SourceMethod | None
    stream_status: StreamStatus | None
    last_trade_at: Timestamp | None
    quality: Quality
    last_verified_end: Timestamp | None
    gap_start: Timestamp | None
    reason: str | None
    backfill: SourceBackfill | None = Field(description="逐来源历史窗口完整度，尚无统计快照时为 null")


class BinanceStatus(SourceStatus):
    venue: Literal["binance"]


class OkxStatus(SourceStatus):
    venue: Literal["okx"]


class BybitStatus(SourceStatus):
    venue: Literal["bybit"]


class CvdStatus(BaseModel):
    market_id: str
    interval: Interval
    coverage_id: Coverage
    asset: Asset
    unit: Literal["coin"]
    supported: bool
    directions: list[Direction]
    status: Literal["warming_up", "monitoring", "data_unavailable"]
    reason: str | None
    continuous_bars: int = Field(ge=0, le=HISTORY_BARS)
    last_verified_end: Timestamp | None
    next_close_at: Timestamp | None
    retry_at: Timestamp | None
    sources: tuple[BinanceStatus, OkxStatus, BybitStatus]
    candidates: list[Candidate]


class CvdStatusResponse(BaseModel):
    as_of: Timestamp
    mode: Mode
    items: list[CvdStatus]


class Pivot(BaseModel):
    close_at: Timestamp
    price: DecimalText
    cvd_qty: DecimalText


class Contribution(BaseModel):
    instrument_id: str
    delta_qty: DecimalText


class BinanceContribution(Contribution):
    venue: Literal["binance"]


class OkxContribution(Contribution):
    venue: Literal["okx"]


class BybitContribution(Contribution):
    venue: Literal["bybit"]


class ChartBar(BaseModel):
    close_at: Timestamp
    high: DecimalText
    low: DecimalText
    cvd_qty: DecimalText


class CvdEvidence(BaseModel):
    kind: Literal["cvd_divergence"]
    algorithm: Literal["pivot_2_2_v1"]
    interval: Interval
    direction: Side
    coverage_id: Coverage
    asset: Asset
    unit: Literal["coin"]
    a: Pivot
    b: Pivot
    distance_bars: int = Field(ge=3, le=30)
    confirmed_at: Timestamp
    verified_at: Timestamp
    baseline_at: Timestamp
    delta_qty: DecimalText
    contributions: tuple[BinanceContribution, OkxContribution, BybitContribution]
    bars: list[ChartBar] = Field(max_length=HISTORY_BARS)
    revision_key: str
