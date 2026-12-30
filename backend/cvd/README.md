# V2 聚合合约 CVD 后端

## 启动和放行

使用 Python 3.10+ 和 FastAPI 单 Worker。配置由 BaseSettings 启动时读取，修改后重启。时间计算使用 UTC，部署主机需要保持系统时钟同步。

```dotenv
CVD_MODE=observe
CVD_SYMBOLS=BTC
CVD_INTERVALS=15m
CVD_DIRECTIONS=bottom
CVD_RETENTION_DAYS=90
```

- `off` 是模板默认值。状态接口仍返回五币和三个周期的组合。
- `observe` 采集、回放并展示候选，确认结果记入后端日志。允许创建规则，正式事件及投递以 `live` 模式启用。
- `live` 只处理本次启动和规则生效线之后的新确认边界。关停或切换模式前已提交的通知仍按原时效投递。
- 配置项接受逗号分隔列表。支持 `BTC,ETH,SOL,DOGE,BNB`、`15m,1h,4h` 和 `bottom,top,both`。币种、周期、方向需同时配置，正在交易的三所合约也需通过目录核验。临时收盘数据缺口会反映在状态中，仍可为通过目录核验的组合建规则。

BTC 先用观察模式核对收盘完整率、延迟及缺口，再按币种和周期扩展。OKX 官方单合约端点的检索上限为最近 1,440 根，90 天是本地保存期。超出交易所可回补范围时，系统会保留缺口。字段和单位以[设计方案 §12 的交易所文档](../../设计方案-v2.0.md#12-核对资料)为依据，WebSocket 客户端使用项目锁定的 websockets 15.0.1。

## API 联调

运行服务后从 `/docs` 读接口，通过 `/openapi.json` 查看 Pydantic 类型。读接口携带同源会话 Cookie。写接口还需 `Origin` 和登录返回的 `X-CSRF-Token`。

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| GET | `/v1/cvd/status` | 可选 `market_id` 和 `interval`。返回 `as_of`、运行模式、支持方向、连续历史、分所质量与历史回补进度及未确认候选 |
| POST | `/v1/rules` | 接受新的 `cvd_divergence` 类型，返回 201、初始版本和 `Location` |
| GET | `/v1/rules`、`/v1/rules/{id}` | 可用 `type=cvd_divergence` 筛选列表。返回生命周期、监控状态及原因 |
| PATCH | `/v1/rules/{id}` | 必须提供当前 `version`。传 `enabled` 暂停或恢复。修改条件时提供完整 `parameters` |
| DELETE | `/v1/rules/{id}?version=N` | 204 软删除，保留以前的事件和通知任务 |
| GET | `/v1/events` | CVD 事件属于 `market_trigger`。支持规则、盘口、渠道状态及确认时间筛选 |
| GET | `/v1/events/{id}` | 返回规则快照、CVD 证据与投递状态。通过 `data_revised` 指示固化证据是否与现存修订号一致。行情清理后为 `null` |

```json
{
  "name": "BTC 15 分钟底背离",
  "market_id": "binance:usdm:BTCUSDT",
  "type": "cvd_divergence",
  "parameters": {
    "coverage_id": "bn_okx_bybit_usdt_perp_coin_v1",
    "interval": "15m",
    "direction": "bottom"
  },
  "delivery_mode": "normal",
  "enabled": true
}
```

前端根据 `supported` 与 `directions` 开放选项。候选的 `right_bars` 为 0 或 1，确认后通过事件详情读取证据。数量是十进制字符串，单位由 `asset` 与 `unit=coin` 给出。证据中 `confirmed_at` 等于事件的 `occurred_at`，`b.close_at` 是第二个波段本身的收盘时刻。三所来源与贡献按 Binance、OKX、Bybit 排列。版本冲突为 409，字段或未开放组合为 422，错误字段在 `error.fields`。

### 分所回补进度

每项 `items[].sources[]` 包含 `backfill`。窗口按所选周期对齐至最近收盘，长度为 35 根所选周期 K 线。计数统一使用 15m 基础段，15m、1h、4h 的目标根数分别是 35、140、560。单所只有通过验证的时段进入分子，缺失、待核或有争议的时段会拉低完整度。进度随滚动窗口或数据修订变化，三所的可判断状态仍以 `status` 和 `continuous_bars` 为准。未计算出快照时 `backfill` 为 `null`，已计算但无完整数据时 `percent` 为 `0`。

```json
{
  "backfill": {
    "window_start_at": "2026-12-30T01:15:00.000Z",
    "window_end_at": "2026-12-30T10:00:00.000Z",
    "verified_15m_bars": 28,
    "expected_15m_bars": 35,
    "percent": 80.0
  }
}
```

通知链接用 `PUBLIC_BASE_URL/#event=<id>`。旧路径可交给 SPA，也可由后端 `/events/{id}` 转到相同锚点。反代仍把 `/v1/` 交给 FastAPI，前端部署需正确设置对外访问地址和同源会话。

## 数据库升级与恢复

启动时幂等创建 `cvd_bars_15m`、`cvd_rule_state` 和相应索引。前者保存每段每所的十进制基础币数量和已验证修订号，后者保存生效线、评估游标及最后跳过原因。CVD 事件、通知任务及游标一起提交，快照保留在原事件表。逐笔成交 ID 与分桶留在内存，日归档只使用临时下载文件。服务重启后通过已验证的收盘段、近期成交重叠及归档重建运行状态。

升级前使用 SQLite 在线备份并在独立副本演练。保留新版代码并设 `CVD_MODE=off` 可关闭 CVD 功能。回退到无法解析 CVD 规则的老版本前，先处理兼容性及新增数据库记录。

## 验证

```zsh
tarena
python -m unittest discover -s tests -v
```

- D01–D07、D10–D12 的后端覆盖位于 `tests/test_cvd_*.py` 及 `tests/test_notifications.py`。隔离用例覆盖历史样本、缺口与修订、最近 A、两根确认、有效期、双向原子入库、迁移、重启、会话和并发。
- 2026-12-30 使用本机代理验到五币的三所目录。五币最近各取 3 根 15m REST 样本，SOL 有 1 根 OKX 数量超出容差，被标记为争议。
- BTCUSDT 的 2026-12-29 UTC 日归档有 96 根 15m 与 Bybit K 线精确对账，三所共 96 段通过校验。BTC 双路 Bybit 短断线实测成交时间间隔约 11.6 秒，缺口内两笔与连续对照流逐笔相同。
- ETH 研究中的第二组 1h 顶部案例从原始三所数据复算，19/19 支 1h K 线完整，A 到 B 净量约 +5,930.782 ETH，结果未触发顶背离。
- 2026-12-30 10:00 UTC 实际收盘时，Binance 与 OKX 完成验证。实例在 09:57 UTC 中途启动，Bybit 近期成交无法证明整个 09:45–10:00 时段的覆盖，故该根标记为缺口，正式 CVD 事件数为 0，V1 Binance 成交流仍为 `live`。
- 前端构建和现有 Chromium 模拟 API 测试通过，覆盖移动及桌面视口、候选、历史证据和登录回跳。
- 本地临时 SQLite 的 60 次 BTC 15m 样本从读取已验证数据到事件入队，P95 约 3.1 ms。生产市场发布、端到端手机实收、全组合连续运行和长周期可判断率需另测。
