# CVD 前端浏览器回归

在 `frontend/` 安装依赖和浏览器。启动 Vite 后，在另一个终端执行测试。

```sh
npm ci
npx playwright install chromium
npm run dev
npm run test:browser
```

测试通过 Playwright 拦截同源 `/v1/` 请求，使用独立的会话、规则、行情和事件快照。无需启动后端或配置 Bark。覆盖 375、390、430、1440px，默认使用 Chromium，三个手机视口启用触摸模拟。

- `TEST_URL` 可修改前端地址，默认 `http://127.0.0.1:5173`。
- `SCREENSHOT_DIR` 可指定截图输出目录，生成 390px 和 1440px 下的规则、编辑器、事件证据和数据健康截图。
- 安装 WebKit 后可运行 `TEST_BROWSER=webkit npm run test:browser`。
