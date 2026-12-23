"""Pydantic request models exposed by the FastAPI OpenAPI contract."""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LoginRequest(RequestModel):
    username: str = Field(..., description="登录用户名", examples=["admin"])
    password: str = Field(..., description="登录密码，不会在响应中返回", json_schema_extra={"format": "password"})


class CreateRuleRequest(RequestModel):
    name: str = Field(..., description="规则名称，去除首尾空白后长度为 1–80 个字符")
    market_id: str = Field(..., description="行情盘口 ID，例如 binance:usdm:BTCUSDT")
    type: Literal["price_level", "price_move"] = Field(
        ..., description="规则类型，price_level 表示到价，price_move 表示急涨急跌"
    )
    parameters: Dict[str, Any] = Field(
        default_factory=dict,
        description="规则参数。price_level 使用 direction 和目标价或区间，direction 可为 up、down 或 any（不区分方向），可选 repeat=true 保持触发后继续监控；price_move 使用窗口、冷却和涨跌阈值",
    )
    delivery_mode: Literal["normal", "ring"] = Field(
        "normal", description="通知方式。ring 需要服务端开启 Bark 响铃配置"
    )
    enabled: StrictBool = Field(True, description="创建后是否立即启用规则")


class UpdateRuleRequest(RequestModel):
    version: StrictInt = Field(..., description="当前规则版本，用于乐观并发控制")
    name: Optional[str] = Field(None, description="新的规则名称")
    delivery_mode: Optional[Literal["normal", "ring"]] = Field(None, description="新的通知方式")
    enabled: Optional[StrictBool] = Field(None, description="是否启用规则。false 表示暂停")
    parameters: Optional[Dict[str, Any]] = Field(None, description="该规则类型的完整参数配置")


class NotificationTestRequest(RequestModel):
    mode: Literal["normal", "ring", "email"] = Field(
        ..., description="测试渠道。normal 为 Bark 普通通知，ring 为响铃通知，email 为 SMTP 邮件"
    )
