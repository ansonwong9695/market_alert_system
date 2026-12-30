"""Pydantic request models exposed by the FastAPI OpenAPI contract."""

from __future__ import annotations

from typing import Any, Annotated, Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictBool, StrictInt

from backend.cvd.contracts import CvdEvidence, CvdParameters


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LoginRequest(RequestModel):
    username: str = Field(..., description="登录用户名", examples=["admin"])
    password: str = Field(..., description="登录密码，不会在响应中返回", json_schema_extra={"format": "password"})


class RuleCreateBase(RequestModel):
    name: str = Field(..., description="规则名称，去除首尾空白后长度为 1–80 个字符")
    market_id: str = Field(..., description="行情盘口 ID，例如 binance:usdm:BTCUSDT")
    delivery_mode: Literal["normal", "ring"] = Field(
        "normal", description="通知方式。ring 需要服务端开启 Bark 响铃配置"
    )
    enabled: StrictBool = Field(True, description="创建后是否立即启用规则")


class PriceRuleCreate(RuleCreateBase):
    type: Literal["price_level", "price_move"] = Field(
        ..., description="规则类型，price_level 表示到价，price_move 表示急涨急跌"
    )
    parameters: Dict[str, Any] = Field(
        default_factory=dict,
        description="规则参数。price_level 使用 direction 和目标价或区间，direction 可为 up、down 或 any（不区分方向），可选 repeat=true 保持触发后继续监控；price_move 使用窗口、冷却和涨跌阈值",
    )


class CvdRuleCreate(RuleCreateBase):
    type: Literal["cvd_divergence"] = Field(description="CVD 背离规则")
    parameters: CvdParameters = Field(description="完整的三所 CVD 规则参数")


class CreateRuleRequest(RootModel[Annotated[PriceRuleCreate | CvdRuleCreate, Field(discriminator="type")]]):
    pass


class UpdateRuleRequest(RequestModel):
    version: StrictInt = Field(..., description="当前规则版本，用于乐观并发控制")
    name: Optional[str] = Field(None, description="新的规则名称")
    delivery_mode: Optional[Literal["normal", "ring"]] = Field(None, description="新的通知方式")
    enabled: Optional[StrictBool] = Field(None, description="是否启用规则。false 表示暂停")
    parameters: Optional[CvdParameters | Dict[str, Any]] = Field(None, description="该规则类型的完整参数配置")


class NotificationTestRequest(RequestModel):
    mode: Literal["normal", "ring", "email"] = Field(
        ..., description="测试渠道。normal 为 Bark 普通通知，ring 为响铃通知，email 为 SMTP 邮件"
    )


class RuleSnapshotBase(BaseModel):
    id: str
    version: int
    name: str
    market_id: str
    delivery_mode: Literal["normal", "ring"]


class PriceRuleSnapshot(RuleSnapshotBase):
    type: Literal["price_level", "price_move"]
    parameters: Dict[str, Any]


class CvdRuleSnapshot(RuleSnapshotBase):
    type: Literal["cvd_divergence"]
    parameters: CvdParameters


class RuleState(BaseModel):
    lifecycle: Literal["active", "paused", "completed"]
    monitor_status: Literal["idle", "monitoring", "warming_up", "data_unavailable", "cooling"]
    monitor_reason: Optional[str]
    created_at: str
    updated_at: str


class PriceRuleResponse(PriceRuleSnapshot, RuleState):
    pass


class CvdRuleResponse(CvdRuleSnapshot, RuleState):
    pass


RuleResponse = PriceRuleResponse | CvdRuleResponse


class RulePage(BaseModel):
    items: list[RuleResponse]
    page: int
    limit: int
    total: int


class DeliveryResponse(BaseModel):
    mode: Literal["normal", "ring", "email"]
    final_channel: Optional[Literal["bark", "email"]]
    fallback_triggered: bool
    status: Literal["pending", "sending", "channel_accepted", "failed", "expired"]
    attempt_count: int
    last_attempt_at: Optional[str]
    accepted_at: Optional[str]
    error_code: Optional[str]


class EventSummary(BaseModel):
    id: str
    kind: Literal["market_trigger", "notification_test"]
    rule_id: Optional[str]
    market_id: Optional[str]
    title: str
    occurred_at: str
    created_at: str
    delivery: DeliveryResponse


class EventPage(BaseModel):
    items: list[EventSummary]
    page: int
    limit: int
    total: int


class PriceEvidence(BaseModel):
    model_config = ConfigDict(extra="allow")
    kind: Literal["price_level", "price_move"]


class EventDetail(EventSummary):
    rule_snapshot: Optional[PriceRuleSnapshot | CvdRuleSnapshot]
    evidence: Optional[PriceEvidence | CvdEvidence]
    data_revised: Optional[bool] = None


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    fields: Optional[Dict[str, str]] = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody
