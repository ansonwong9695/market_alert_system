import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import {
  at,
  coverage,
  marketId,
  ruleFixture,
  statusFixture,
  eventFixture,
} from "./cvd-fixtures.mjs";

const { chromium, webkit } = await import("playwright");
const engine = process.env.TEST_BROWSER === "webkit" ? webkit : chromium;
const base = process.env.TEST_URL || "http://127.0.0.1:5173";
const screenshots = process.env.SCREENSHOT_DIR;
const session = {
  username: "test",
  csrf_token: "mock",
  expires_at: at("23:00"),
};
const market = {
  id: marketId,
  coin: "BTC",
  symbol: "BTCUSDT",
  availability: "supported",
  tick_size: "0.1",
  reason: null,
};
const liveHealth = {
  market_id: marketId,
  status: "live",
  ws_connected: true,
  last_trade: { price: "99200", traded_at: at("01:43"), trade_id: "fixture" },
  last_received_at: at("01:43"),
  last_gap_at: null,
  reason: null,
};

function eventSummary({ evidence, rule_snapshot, data_revised, ...summary }) {
  return summary;
}
function listing(items, params) {
  const page = Number(params?.get("page") || 1);
  const limit = Number(params?.get("limit") || 100);
  const start = (page - 1) * limit;
  return {
    items: items.slice(start, start + limit),
    page,
    limit,
    total: items.length,
  };
}

async function intercept(page, { authenticated = true } = {}) {
  const mock = {
    rules: [structuredClone(ruleFixture)],
    requests: [],
    status: statusFixture(),
    authenticated,
    statusFailure: false,
    nextConflict: false,
    nextInvalid: false,
    nextTimeout: false,
    statusReads: 0,
    extraEvents: [],
  };
  const error = (route, status, code, message, fields) =>
    route.fulfill({
      status,
      json: {
        error: {
          code,
          message,
          request_id: "fixture",
          ...(fields ? { fields } : {}),
        },
      },
    });
  const priceEvent = {
    ...eventFixture,
    id: "event-price",
    title: "BTC 到价提醒",
    rule_snapshot: null,
    data_revised: null,
    evidence: {
      kind: "price_level",
      direction: "up",
      current: { price: "99210", traded_at: at("01:44") },
      previous: { price: "99200" },
    },
  };
  const testEvent = {
    ...eventFixture,
    id: "event-test",
    title: "普通通知测试",
    kind: "notification_test",
    rule_id: null,
    market_id: null,
    evidence: null,
    rule_snapshot: null,
    data_revised: null,
  };
  await page.route("**/v1/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = decodeURIComponent(url.pathname);
    const method = req.method();
    const body = req.postDataJSON();
    if (path === "/v1/session" && method === "POST") {
      mock.authenticated = true;
      return route.fulfill({ json: session });
    }
    if (!mock.authenticated)
      return error(route, 401, "unauthenticated", "请登录");
    if (path === "/v1/session") return route.fulfill({ json: session });
    if (path === "/v1/cvd/status") {
      mock.statusReads++;
      if (mock.statusFailure)
        return error(route, 503, "service_unavailable", "状态服务暂不可用");
      return route.fulfill({ json: mock.status });
    }
    if (path === "/v1/markets")
      return route.fulfill({ json: listing([market]) });
    if (path === `/v1/markets/${marketId}/price`)
      return route.fulfill({
        json: {
          market_id: marketId,
          price: "99200",
          status: "live",
          reason: null,
        },
      });
    if (path === "/v1/data-health")
      return route.fulfill({ json: listing([liveHealth]) });
    if (path === "/v1/events")
      return route.fulfill({
        json: listing(
          [
            eventSummary(eventFixture),
            eventSummary(priceEvent),
            ...mock.extraEvents,
          ],
          url.searchParams,
        ),
      });
    if (path === "/v1/events/event-cvd")
      return route.fulfill({ json: eventFixture });
    if (path === "/v1/events/event-price")
      return route.fulfill({ json: priceEvent });
    if (path === "/v1/events/event-test")
      return route.fulfill({ json: testEvent });
    if (path === "/v1/rules" && method === "GET")
      return route.fulfill({ json: listing(mock.rules, url.searchParams) });
    if (path === "/v1/rules" && method === "POST") {
      assert.equal(req.headers()["x-csrf-token"], "mock");
      mock.requests.push({ method, body });
      if (mock.nextTimeout) {
        mock.nextTimeout = false;
        return route.abort("failed");
      }
      if (mock.nextInvalid) {
        mock.nextInvalid = false;
        return error(route, 422, "invalid_parameters", "该周期暂时无法配置", {
          "parameters.interval": "unsupported_interval",
        });
      }
      await new Promise((resolve) => setTimeout(resolve, 75));
      const { enabled, ...fields } = body;
      const rule = {
        ...ruleFixture,
        ...fields,
        id: `created-${mock.requests.length}`,
        lifecycle: enabled ? "active" : "paused",
      };
      mock.rules.push(rule);
      return route.fulfill({ status: 201, json: rule });
    }
    if (path === "/v1/notifications/test" && method === "POST") {
      assert.equal(req.headers()["x-csrf-token"], "mock");
      mock.requests.push({ method, body, path });
      return route.fulfill({ status: 201, json: { event_id: testEvent.id } });
    }
    const rule = mock.rules.find((item) => path === `/v1/rules/${item.id}`);
    if (rule && method === "GET") return route.fulfill({ json: rule });
    if (rule && method === "PATCH") {
      assert.equal(req.headers()["x-csrf-token"], "mock");
      mock.requests.push({ method, body, id: rule.id });
      if (mock.nextConflict) {
        mock.nextConflict = false;
        rule.version++;
        rule.delivery_mode = "ring";
        return error(route, 409, "version_conflict", "规则版本已变化");
      }
      assert.equal(body.version, rule.version);
      const { enabled, version, ...changes } = body;
      Object.assign(rule, changes, { version: version + 1 });
      if (enabled !== undefined) rule.lifecycle = enabled ? "active" : "paused";
      return route.fulfill({ json: rule });
    }
    if (rule && method === "DELETE") {
      assert.equal(req.headers()["x-csrf-token"], "mock");
      assert.equal(Number(url.searchParams.get("version")), rule.version);
      mock.requests.push({ method, id: rule.id });
      mock.rules = mock.rules.filter((item) => item !== rule);
      return route.fulfill({ status: 204 });
    }
    return error(route, 404, "not_found", "事件或资源不存在");
  });
  return mock;
}

async function visible(locator) {
  await locator.waitFor({ state: "visible" });
}
async function assertLayout(page, width) {
  const overflow = await page.evaluate(() => {
    const failures = [];
    if (document.documentElement.scrollWidth > window.innerWidth + 1)
      failures.push("page");
    for (const element of document.querySelectorAll(
      ".cvd-editor, .cvd-event-modal, .cvd-health, .cvd-chart-card, .cvd-rule-row, .cvd-raw-table",
    )) {
      if (
        element.getBoundingClientRect().width &&
        element.scrollWidth > element.clientWidth + 1
      )
        failures.push(element.className);
    }
    const dialog = document.querySelector(".cvd-editor, .cvd-event-modal");
    if (dialog) {
      const header = dialog
        .querySelector(".modal-header")
        .getBoundingClientRect();
      const footer = dialog
        .querySelector(".modal-footer")
        .getBoundingClientRect();
      if (
        header.top < -1 ||
        footer.bottom > window.innerHeight + 1 ||
        header.bottom > footer.top
      )
        failures.push("dialog actions");
    }
    return failures;
  });
  assert.deepEqual(overflow, [], `layout at ${width}px`);
}

async function capture(page, name, width) {
  if (screenshots && (width === 390 || width === 1440)) {
    await page
      .locator(".toast")
      .first()
      .waitFor({ state: "hidden", timeout: 5000 });
    const fullPage = name === "health" || name === "rules";
    await page.screenshot({
      fullPage,
      style:
        fullPage && width === 390
          ? "body { position: relative; } .mobile-nav { position: absolute; }"
          : undefined,
      path: join(screenshots, `${name}-${width}.png`),
      animations: "disabled",
    });
  }
}

function nav(page, width, desktop, mobile) {
  const name = width < 761 ? "移动导航" : "主导航";
  return page
    .getByRole("navigation", { name })
    .getByRole("button", { name: width < 761 ? mobile : desktop, exact: true });
}

async function openForm(page, type) {
  await page.getByRole("button", { name: "新建规则" }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("规则类型").selectOption(type);
  return dialog;
}

async function openCvdEvent(page, width) {
  await nav(page, width, "触发事件", "事件").click();
  await page.getByRole("button", { name: /BTC 15m 底背离已确认/ }).click();
  const dialog = page.getByRole("dialog");
  await visible(dialog.getByText("+12 BTC", { exact: true }));
  await visible(dialog.getByText("99,200 → 98,730", { exact: true }));
  assert.match(page.url(), /#event=event-cvd$/);
  return dialog;
}

async function checkViewport(browser, width) {
  const mobile = width < 761;
  const context = await browser.newContext({
    viewport: { width, height: mobile ? 844 : 1000 },
    isMobile: mobile,
    hasTouch: mobile,
    timezoneId: "Asia/Shanghai",
  });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    // Some browsers return a promise from scrollTo.
    await page.addInitScript(() => {
      const scrollTo = window.scrollTo.bind(window);
      window.scrollTo = (...args) => {
        scrollTo(...args);
        return Promise.resolve();
      };
    });
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    page.on("console", (message) => {
      if (
        message.type() === "error" &&
        !message.text().startsWith("Failed to load resource")
      )
        pageErrors.push(message.text());
    });
    const mock = await intercept(page);
    await page.goto(base);
    const seeded = page.getByRole("row").filter({ hasText: ruleFixture.name });
    await visible(seeded.getByText("候选底背离 · 待确认 1/2"));
    await visible(seeded.getByText("3/3 数据完整"));
    await visible(seeded.getByText("仅观察，不发通知"));
    await assertLayout(page, width);
    await capture(page, "rules", width);

    const editor = await openForm(page, "cvd_divergence");
    await visible(editor.getByText(/等待 30 分钟/));
    await assertLayout(page, width);
    await capture(page, "editor", width);
    const interval = editor.getByLabel("周期", { exact: true });
    const direction = editor.getByLabel("背离方向", { exact: true });
    await interval.selectOption("1h");
    await visible(editor.getByText(/等待 2 小时/));
    await visible(editor.getByText("预热中", { exact: true }));
    await direction.selectOption("both");
    await interval.selectOption("4h");
    await visible(editor.getByText(/等待 8 小时/));
    await visible(editor.getByText("2/3 数据完整", { exact: true }));
    assert.equal(await direction.inputValue(), "both");
    await visible(editor.getByText("当前周期未开放所选方向，请选择可用方向。"));
    assert.equal(
      await editor.getByRole("button", { name: "创建规则" }).isDisabled(),
      true,
    );
    assert.equal(
      await direction
        .locator("option[value=top]")
        .evaluate((option) => option.disabled),
      true,
    );
    await interval.selectOption("15m");
    await direction.selectOption("top");
    await editor.getByLabel("规则名称").fill("BTC 测试顶背离");
    await editor.getByRole("button", { name: /响铃约 30 秒/ }).click();
    await editor.getByRole("button", { name: "创建规则" }).dblclick();
    await visible(page.getByText("BTC 测试顶背离", { exact: true }));
    assert.deepEqual(mock.requests, [
      {
        method: "POST",
        body: {
          name: "BTC 测试顶背离",
          market_id: marketId,
          type: "cvd_divergence",
          parameters: {
            interval: "15m",
            direction: "top",
            coverage_id: coverage,
          },
          delivery_mode: "ring",
          enabled: true,
        },
      },
    ]);
    const created = page.getByRole("row").filter({ hasText: "BTC 测试顶背离" });
    assert.equal(await created.getByText("候选底背离 · 待确认 1/2").count(), 0);

    await created.getByRole("button", { name: "编辑 BTC 测试顶背离" }).click();
    await editor.getByLabel("周期", { exact: true }).selectOption("1h");
    await editor.getByLabel("背离方向", { exact: true }).selectOption("both");
    await editor.getByRole("button", { name: "保存修改" }).click();
    await visible(created.getByText("1h · 双向背离"));
    await visible(created.getByText("连续历史 5/35"));
    assert.deepEqual(mock.requests.at(-1).body, {
      version: 1,
      parameters: { interval: "1h", direction: "both", coverage_id: coverage },
    });
    await created.getByRole("button", { name: "暂停 BTC 测试顶背离" }).click();
    await visible(created.getByText("已暂停", { exact: true }));
    await created.getByRole("button", { name: "恢复 BTC 测试顶背离" }).click();
    await visible(created.getByText("预热中", { exact: true }));
    await created.getByRole("button", { name: "复制 BTC 测试顶背离" }).click();
    assert.equal(
      await editor.getByLabel("周期", { exact: true }).inputValue(),
      "1h",
    );
    assert.equal(
      await editor.getByLabel("背离方向", { exact: true }).inputValue(),
      "both",
    );
    await editor.getByRole("button", { name: "取消" }).click();
    assert.equal(
      mock.requests.filter(({ method }) => method === "POST").length,
      1,
    );

    await created.getByRole("button", { name: "删除 BTC 测试顶背离" }).click();
    const undo = page.getByRole("button", { name: "撤回删除 BTC 测试顶背离" });
    await visible(undo);
    assert.match(await undo.locator("..").innerText(), /10 秒/);
    await undo.click();
    assert.equal(
      mock.requests.filter(({ method }) => method === "DELETE").length,
      0,
    );
    await visible(created);
    if (width === 390) {
      await page.clock.install();
      await created
        .getByRole("button", { name: "删除 BTC 测试顶背离" })
        .click();
      await page.clock.runFor(8_500);
      assert.equal(
        mock.requests.filter(({ method }) => method === "DELETE").length,
        0,
      );
      const deleted = page.waitForRequest((req) => req.method() === "DELETE");
      await page.clock.runFor(1_500);
      await deleted;
      await visible(page.getByText("规则已删除", { exact: true }));
      assert.equal(
        mock.rules.some(({ name }) => name === "BTC 测试顶背离"),
        false,
      );
    }

    await nav(page, width, "CVD 数据健康", "CVD 健康").click();
    await visible(page.getByRole("heading", { name: "CVD 数据健康" }));
    const venue = (name) =>
      page
        .getByRole("article")
        .filter({ has: page.getByRole("heading", { name, exact: true }) });
    const healthPeriod = page.getByLabel("周期", { exact: true });
    await visible(venue("Bybit").getByText("80%（28/35）", { exact: true }));
    await healthPeriod.selectOption("1h");
    await visible(
      venue("Binance").getByText("95.7%（134/140）", { exact: true }),
    );
    await page
      .locator(".cvd-health-controls select")
      .first()
      .selectOption("binance:usdm:ETHUSDT");
    await visible(venue("Bybit").getByText("等待统计", { exact: true }));
    await page
      .locator(".cvd-health-controls select")
      .first()
      .selectOption(marketId);
    await healthPeriod.selectOption("4h");
    await visible(venue("OKX").getByText("0%（0/560）", { exact: true }));
    await visible(
      venue("Bybit").getByText("80.2%（449/560）", { exact: true }),
    );
    assert.deepEqual(
      await venue("Bybit")
        .locator("time")
        .evaluateAll((times) => times.map((time) => time.dateTime)),
      ["2026-12-24T04:00:00Z", at("00:00")],
    );
    await visible(page.getByText("BTC · 数据异常 · 监控暂停", { exact: true }));
    await visible(page.getByText("2/3 数据完整", { exact: true }));
    await visible(page.getByText("已断开", { exact: true }));
    await visible(page.getByText(/到价提醒可运行/));
    await assertLayout(page, width);
    await capture(page, "health", width);

    const event = await openCvdEvent(page, width);
    await visible(event.getByText("−1 BTC", { exact: true }));
    await visible(event.getByText("3/3 数据完整", { exact: false }));
    await visible(event.getByText("渠道已接收", { exact: true }));
    const range = event.getByRole("slider", { name: "查看收盘数据" });
    assert.equal(await range.inputValue(), "5");
    await range.press("ArrowRight");
    assert.equal(await range.inputValue(), "6");
    const graph = event.getByRole("img", { name: /价格高低区间与 CVD 折线/ });
    if (mobile) await graph.tap({ position: { x: 54, y: 80 } });
    else await graph.click({ position: { x: 54, y: 80 } });
    assert.equal(await range.inputValue(), "0");
    await event.getByRole("button", { name: "切换到 UTC" }).click();
    await visible(event.getByText("2026-12-30 02:00:00", { exact: true }));
    await event.getByText("查看原始数值", { exact: true }).click();
    await visible(event.getByRole("columnheader", { name: "最低 USDT" }));
    await assertLayout(page, width);
    await event.getByText("查看原始数值", { exact: true }).click();
    await event.locator(".event-modal-body").evaluate((body) => {
      body.scrollTop = 0;
    });
    await capture(page, "evidence", width);
    if (screenshots && (width === 390 || width === 1440)) {
      await event.locator(".cvd-contributions").scrollIntoViewIfNeeded();
      await capture(page, "contributions", width);
    }
    await page.goBack();
    await event.waitFor({ state: "hidden" });
    await visible(page.getByRole("heading", { name: "触发事件" }));
    assert.deepEqual(pageErrors, []);
    console.log(
      `PASS ${engine.name()} ${width}px · CVD CRUD、预热与缺口、候选、证据图表、浏览器返回和布局`,
    );
  } finally {
    await context.close();
  }
}

async function checkErrorsAndLegacy(browser) {
  const page = await browser.newPage({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });
  try {
    page.setDefaultTimeout(5000);
    const mock = await intercept(page, { authenticated: false });
    await page.goto(`${base}/events/event-cvd`);
    await visible(page.getByText("登录后将打开通知对应的事件。"));
    await page.getByLabel("密码").fill("fixture-password");
    await page.getByRole("button", { name: "登录", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await visible(dialog.getByText("+12 BTC", { exact: true }));
    await page.evaluate(() => {
      location.hash = "event=event-price";
    });
    await visible(dialog.getByText("前一笔成交"));
    await page.evaluate(() => {
      location.hash = "event=missing";
    });
    await visible(dialog.getByRole("alert").getByText("事件或资源不存在"));
    await dialog.getByRole("button", { name: "关闭" }).click();
    assert.equal(new URL(page.url()).pathname, "/");
    await nav(page, 390, "规则管理", "规则").click();

    mock.nextConflict = true;
    await page
      .getByRole("button", { name: `编辑 ${ruleFixture.name}` })
      .click();
    await dialog.getByLabel("规则名称").fill("保留我的草稿");
    await dialog.getByRole("button", { name: "保存修改" }).click();
    await visible(dialog.getByRole("alert").getByText(/规则已更新到 v2/));
    assert.equal(
      await dialog.getByLabel("规则名称").inputValue(),
      "保留我的草稿",
    );
    assert.equal(
      await dialog
        .getByRole("button", { name: /响铃约 30 秒/ })
        .getAttribute("aria-pressed"),
      "true",
    );
    await dialog.getByRole("button", { name: "确认并保存" }).click();
    await visible(page.getByText("保留我的草稿", { exact: true }));
    assert.deepEqual(mock.requests.at(-1).body, {
      version: 2,
      name: "保留我的草稿",
    });

    const editor = await openForm(page, "cvd_divergence");
    mock.nextInvalid = true;
    await editor.getByRole("button", { name: "创建规则" }).click();
    await visible(editor.getByRole("alert").getByText("该周期暂时无法配置"));
    assert.equal(
      await editor
        .getByLabel("周期", { exact: true })
        .getAttribute("aria-invalid"),
      "true",
    );
    mock.nextTimeout = true;
    await editor.getByRole("button", { name: "创建规则" }).click();
    await visible(
      editor.getByRole("alert").getByText("网络连接失败，请稍后重试。"),
    );
    await editor.getByRole("button", { name: "取消" }).click();

    const reads = mock.statusReads;
    mock.statusFailure = true;
    await page.evaluate(() =>
      document.dispatchEvent(new Event("visibilitychange")),
    );
    await visible(page.getByText(/CVD 状态已过期/));
    assert.ok(mock.statusReads > reads);
    const stale = page.getByRole("row").filter({ hasText: "保留我的草稿" });
    await visible(stale.getByText("状态已过期", { exact: true }));
    assert.equal(
      await stale.getByText("候选底背离", { exact: false }).count(),
      0,
    );
    mock.statusFailure = false;
    await page.getByRole("button", { name: "刷新数据" }).first().click();
    await visible(stale.getByText("候选底背离 · 待确认 1/2"));

    mock.status.mode = "off";
    mock.status.items = mock.status.items.map((item) => ({
      ...item,
      supported: false,
      directions: [],
      status: "data_unavailable",
      candidates: [],
      reason: "CVD 已关闭",
    }));
    await page.getByRole("button", { name: "刷新数据" }).first().click();
    await visible(page.getByText("CVD 监控已关闭", { exact: true }));
    await stale.getByRole("button", { name: "暂停 保留我的草稿" }).click();
    const resume = stale.getByRole("button", { name: "恢复 保留我的草稿" });
    await visible(resume);
    assert.equal(await resume.isDisabled(), true);

    const price = await openForm(page, "price_level");
    await price.getByLabel(/目标价格/).fill("99500");
    await price.getByRole("button", { name: "创建规则" }).click();
    await visible(page.getByText("BTC 99,500 向上穿越警报", { exact: true }));
    assert.equal(mock.requests.at(-1).body.parameters.target_price, "99500");
    const move = await openForm(page, "price_move");
    await move.getByRole("button", { name: "创建规则" }).click();
    await visible(
      move.getByRole("alert").getByText("请至少填写一个涨跌阈值。"),
    );
    await move.getByLabel(/急涨阈值/).fill("2");
    await move.getByRole("button", { name: "创建规则" }).click();
    await visible(page.getByText("BTC 急涨2% 警报", { exact: true }));
    assert.equal(mock.requests.at(-1).body.parameters.up_pct, "2");
    await nav(page, 390, "行情与通知", "行情").click();
    await page.getByRole("button", { name: "测试普通通知" }).click();
    await visible(
      dialog.getByText("该事件由测试通知请求产生，没有行情触发证据。"),
    );
    assert.deepEqual(mock.requests.at(-1).body, { mode: "normal" });
    console.log(
      "PASS API 409 / 422 / 503、网络失败、前台恢复、关闭模式、登录回跳、第一版规则与测试通知",
    );
  } finally {
    await page.close();
  }
}

async function checkLandscape(browser) {
  const page = await browser.newPage({
    viewport: { width: 844, height: 390 },
    isMobile: true,
    hasTouch: true,
  });
  try {
    page.setDefaultTimeout(5000);
    const mock = await intercept(page);
    mock.extraEvents = Array.from({ length: 99 }, (_, index) => ({
      ...eventSummary(eventFixture),
      id: `paged-${index}`,
      title: `历史 CVD 事件 ${index}`,
    }));
    await page.goto(base);
    await visible(page.getByRole("navigation", { name: "移动导航" }));
    const editor = await openForm(page, "cvd_divergence");
    await visible(editor.getByRole("button", { name: "创建规则" }));
    await assertLayout(page, 844);
    await editor.getByLabel("周期", { exact: true }).press("Escape");
    await editor.waitFor({ state: "hidden" });
    await nav(page, 390, "触发事件", "事件").click();
    const pagination = page.getByRole("navigation", { name: "事件分页" });
    await pagination.getByRole("button", { name: "下一页" }).click();
    await visible(page.getByRole("button", { name: /历史 CVD 事件 98/ }));
    assert.match(await pagination.innerText(), /2 \/ 2/);
    await pagination.getByRole("button", { name: "上一页" }).click();
    await visible(page.getByRole("button", { name: /BTC 15m 底背离已确认/ }));
    console.log(`PASS ${engine.name()} 844×390 · 横屏、键盘关闭和事件分页`);
  } finally {
    await page.close();
  }
}

if (screenshots) await mkdir(screenshots, { recursive: true });
const browser = await engine.launch({
  executablePath: process.env.CHROMIUM_PATH,
});
try {
  for (const width of [375, 390, 430, 1440])
    await checkViewport(browser, width);
  await checkErrorsAndLegacy(browser);
  await checkLandscape(browser);
} finally {
  await browser.close();
}
