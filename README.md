# 行情预警系统

## 前端本地开发

使用 Node.js 18 或更高版本，在前端目录执行：

```zsh
cd frontend
npm install
npm run dev
```

打开 `http://127.0.0.1:5173/`。Vite 将 `/v1` 请求代理到 `http://127.0.0.1:8000`，开发时需要 API 服务已经运行。生产构建可用 `npm run build`，产物位于 `frontend/dist/`。

## 本地启动

需要 Python 3.10 或更高版本。使用 zsh 中配置的 `tarena` 环境时，在仓库根目录安装或更新后端依赖。

```zsh
tarena
python -m pip install -e .
```

首次配置时，复制 `.env.example` 为 `.env` 并设置自己的 `APP_PASSWORD`。保留已有的 `.env`，然后启动后端。

```zsh
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
```

后端通过 Pydantic Settings `BaseSettings` 在启动时自动读取项目根目录的 `.env`。进程环境中已有的同名变量优先，编辑 `.env` 后重启后端即可生效。启动命令可以直接用于宝塔 Nginx 的本机上游，`PUBLIC_BASE_URL` 填浏览器实际访问的地址（含协议和对外端口）。从项目根目录启动可使默认的数据库相对路径指向项目下的 `data/alerts.db`。

模板中的 `HTTPS_PROXY` 用于 Binance REST 和 Bark 的 HTTPS 请求，`wss_proxy` 用于 Binance WebSocket，两者均支持 `NO_PROXY`。模板端口对应本地代理，部署时按服务器的网络环境配置。若使用 SOCKS 代理，可将 `wss_proxy` 改为 `socks5h://127.0.0.1:7891`，并执行 `python -m pip install -e '.[proxy]'`。

浏览器打开 `http://127.0.0.1:8000/docs` 查看 API，探活地址为 `http://127.0.0.1:8000/healthz`。使用 `.env` 中的账号密码登录。不要用 `localhost` 替代 `127.0.0.1`，因为同源和 CSRF 校验按配置的 `PUBLIC_BASE_URL` 执行。

登录后可调用 `GET /v1/markets/{market_id}/price` 查询指定盘口的最新有效成交价。返回值中的 `price`、`trade_id` 和 `traded_at` 在尚未收到第一笔成交时为 `null`，需要结合 `status` 和 `reason` 判断行情是否可用。`GET /v1/data-health` 仍用于批量查看各盘口的连接和健康状态。

服务启动后会从 Binance USD-M `exchangeInfo` 校验 BTC、ETH、DOGE、SOL、BNB USDT 永续盘口，并连接聚合成交流。网络暂不可用时 API 仍可启动，市场会显示不可用原因并持续重试。

未配置 Bark 时，规则事件仍会保存，通知任务按真实发送失败流程结束。测试通知不会伪造渠道成功状态。响铃和邮件测试需配置对应服务端环境变量。登录、创建规则、修改规则和通知测试的 JSON 请求体已经声明为 Pydantic 模型，打开 `/docs` 后可以直接看到字段和示例。

## SMTP 邮件兜底

在 `.env` 中填写 SMTP 配置。QQ 邮箱示例如下，`SMTP_PASS` 填写邮箱开启 SMTP 后取得的授权码。

```dotenv
SMTP_HOST=smtp.qq.com
SMTP_PORT=587
SMTP_SECURE=false
SMTP_USER='你的QQ邮箱@qq.com'
SMTP_PASS='你的SMTP授权码'
MAIL_FROM='你的QQ邮箱@qq.com'
MAIL_TO='收件邮箱地址'
```

`SMTP_SECURE=false` 使用 STARTTLS 升级加密，服务端必须支持 STARTTLS。`SMTP_SECURE=true` 在连接建立时直接使用 TLS，通常配合 465 端口。两种方式均校验服务器证书。当前支持单个收件地址。

邮件使用 `aiosmtplib==3.0.2` 异步发送，单次网络操作超时为 4 秒，整次投递最多等待 15 秒。SMTP 直接连接配置的邮件服务器。`HTTPS_PROXY` 和 `wss_proxy` 分别用于 HTTP 与 WebSocket 连接。

修改 `.env` 后重启服务。直接测试邮件时，登录后向 `/v1/notifications/test` 发送 `{"mode":"email"}`，携带会话 Cookie、Origin 和 `X-CSRF-Token`。返回的 `event_id` 可用于查询 `/v1/events/{id}` 的投递状态。SMTP 配置缺失或端口、布尔值无效时，邮件测试返回 `422`。

Bark 初次发送及三次重试耗尽后会通过 SMTP 兜底。`channel_accepted` 表示 SMTP 服务器接收了邮件，实际收件需检查邮箱。真实授权码和实际收件验收仍需在本地完成。

## 第二版 CVD

默认 `CVD_MODE=off`。首次联调可在 `.env` 设为 `CVD_MODE=observe`，保留 BTC、15m 和底背离的默认范围，重启单 Worker。收盘采集通过同一 `HTTPS_PROXY` 连接 Binance、OKX、Bybit 和 Bybit 日归档，通过 `wss_proxy` 连接 Bybit 公开成交流。

[后端联调与迁移说明](backend/cvd/README.md)

## 测试

```zsh
tarena
python -m unittest discover -s tests -v
```

测试使用隔离的 SQLite 临时文件，不会写入 `data/alerts.db`。
