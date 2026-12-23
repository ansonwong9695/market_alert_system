(function () {
  "use strict";

  /* ================= 1. 初始化与主题管理 ================= */
  const app = document.querySelector("#app");
  const page = document.body.dataset.page;
  const eventHash = /^#evt-(01|02|test)$/.test(location.hash);
  const workspace = eventHash ||
    new URLSearchParams(location.search).get("view") !== "boards";

  let view = eventHash ? "detail" :
    new URLSearchParams(location.search).get("screen") === "events" ? "events" : "rules";
  let eventView = "list";
  const compact = window.matchMedia("(max-width: 1120px)");

  function initTheme() {
    const saved = localStorage.getItem("alert-proto-theme");
    const prefersDark = window.matchMedia?.(
      "(prefers-color-scheme: dark)",
    ).matches;
    const theme = saved || (prefersDark ? "dark" : "light");
    document.documentElement.dataset.theme = theme;
  }
  initTheme();

  function toggleTheme() {
    const next =
      document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("alert-proto-theme", next);
    const toggle = app.querySelector('[data-action="toggle-theme"]');
    const label = next === "dark" ? "切换浅色模式" : "切换深色模式";
    toggle.innerHTML = icon(next === "dark" ? "sun" : "moon");
    toggle.title = label;
    toggle.setAttribute("aria-label", label);
    toast(next === "dark" ? "已切换为深色模式" : "已切换为浅色模式");
  }

  /* ================= 2. 静态配置与图标 ================= */
  const files = {
    core: "01-core.html",
    ops: "02-operations.html",
    cvd: "03-cvd.html",
  };
  const copy = {
    core: {
      tab: "核心流程",
      title: "行情预警工作台",
      description: "管理到价与急涨急跌规则，查看每次提醒的触发证据。",
    },
    ops: {
      tab: "运行与异常",
      title: "行情健康与通知测试",
      description: "检查五个候选盘口，模拟断线恢复和 Bark 通知状态。",
    },
    cvd: {
      tab: "后续扩展",
      title: "聚合永续 CVD",
      description: "预览多交易所聚合 CVD 顶底背离的条件、确认周期和证据。",
    },
  };

  const panels = {
    core: [
      ["rule-board", "规则", "list"],
      ["editor-board", "规则表单", "edit"],
      ["event-board", "事件", "clock"],
    ],
    ops: [
      ["health-board", "盘口", "pulse"],
      ["notify-board", "通知测试", "bell"],
      ["recovery-board", "异常恢复", "info"],
    ],
    cvd: [
      ["cvd-overview", "信号概览", "chart"],
      ["cvd-rule", "规则配置", "edit"],
      ["cvd-evidence", "确认依据", "check"],
    ],
  };
  let activePanel = panels[page][0][0];

  const paths = {
    pulse:
      '<path d="M3 12h18" stroke-dasharray="2.5 2.5" opacity=".65"/><path d="m4 17 5-3 3 1 7-9"/><circle cx="19" cy="6" r="1.4" fill="currentColor" stroke="none"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    edit: '<path d="M4 20l4.4-1 11-11a2 2 0 0 0-2.8-2.8l-11 11L4 20zm10-12 3 3"/>',
    bell: '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9m-8 12a2 2 0 0 0 4 0"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
    arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
    back: '<path d="m12 5-7 7 7 7m-7-7h15"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
    list: '<path d="M5 7h14M5 12h14M5 17h14"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v6l4 2"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    chart: '<path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>',
    moon: '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
  };

  /* ================= 3. 基础工具函数 ================= */
  const icon = (name, size = 16) =>
    `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name]}</svg>`;

  const esc = (x) =>
    String(x ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );

  const money = (x) => {
    if (x === "" || x == null) return "—";
    const [whole, fraction] = String(x).split(".");
    return (
      whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") +
      (fraction === undefined ? "" : "." + fraction)
    );
  };

  const moneyFor = (x, market) =>
    money(x == null ? null : Number(x).toFixed(market?.digits ?? 2));
  const pct = (x) =>
    (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(2) + "%";

  const pill = (label, kind = "", dot = true) =>
    `<span class="pill ${kind}">${dot ? '<i class="status-dot" aria-hidden="true"></i>' : ""}${esc(label)}</span>`;

  const btn = (label, action, options = {}) =>
    `<button type="button" class="btn ${options.cls || ""}" data-action="${action}"${options.id ? ` data-id="${esc(options.id)}"` : ""}${options.title ? ` title="${esc(options.title)}" aria-label="${esc(options.title)}"` : ""}${options.disabled ? " disabled" : ""}>${options.icon ? icon(options.icon) : ""}${esc(label)}</button>`;

  const note = (head, body, kind = "") =>
    `<div class="note ${kind}"><div class="note-line">${icon("info", 15)}<div><strong>${esc(head)}</strong>${esc(body)}</div></div></div>`;

  const headline = (
    title,
    sub = "",
    action = "",
    tag = workspace ? "h1" : "h3",
  ) =>
    `<div class="headline"><div><${tag} class="view-title">${esc(title)}</${tag}>${sub ? `<p>${esc(sub)}</p>` : ""}</div>${action}</div>`;

  const board = (id, title, content) =>
    `<section class="board" id="${id}" aria-labelledby="${id}-title" tabindex="-1"><div class="board-top"><h2 id="${id}-title">${esc(title)}</h2></div><span class="ui-boundary-label" aria-hidden="true">系统 UI</span><div class="frame"><div class="frame-content">${content}</div></div></section>`;

  const opts = (items, sel) =>
    items
      .map(
        ([val, label, disabled]) =>
          `<option value="${esc(val)}"${val === sel ? " selected" : ""}${disabled ? " disabled" : ""}>${esc(label)}</option>`,
      )
      .join("");

  const select = (label, key, items, sel, attr = "data-field") =>
    `<label class="field">${esc(label)}<select ${attr}="${key}" aria-label="${esc(label)}">${opts(items, sel)}</select></label>`;

  const segment = (name, items, sel) =>
    `<div class="segment" role="group" aria-label="${esc(name)}">${items.map(([value, label]) => `<button type="button" data-action="${value}" aria-pressed="${value === sel}">${esc(label)}</button>`).join("")}</div>`;

  const metric = (name, text, cls = "") =>
    `<div class="metric"><span>${esc(name)}</span><strong class="num ${cls}">${esc(text)}</strong></div>`;

  const themeBtn = () => {
    const isDark = document.documentElement.dataset.theme === "dark";
    return btn("", "toggle-theme", {
      cls: "icon-only",
      icon: isDark ? "sun" : "moon",
      title: isDark ? "切换浅色模式" : "切换深色模式",
    });
  };

  /* ================= 4. 模拟业务数据与状态 ================= */
  const markets = {
    BTC: { price: 98500, digits: 1, reason: "", age: "2 秒前" },
    ETH: { price: 3480.55, digits: 2, reason: "", age: "3 秒前" },
    DOGE: {
      price: null,
      digits: 5,
      reason: "尚未核实该盘口的交易品种与部署连通性。",
    },
    SOL: { price: null, digits: 2, reason: "尚未完成实际成交覆盖验证。" },
    BNB: { price: null, digits: 2, reason: "尚未完成部署网络验证。" },
  };

  let rules = [
    {
      id: "r1",
      name: "BTC 上穿 100,000",
      coin: "BTC",
      type: "level",
      direction: "up",
      target: "100000",
      mode: "normal",
      life: "active",
    },
    {
      id: "r2",
      name: "ETH 5 分钟急跌",
      coin: "ETH",
      type: "move",
      window: "300",
      down: "2",
      up: "",
      cooldown: "60",
      mode: "normal",
      life: "active",
      warming: true,
    },
    {
      id: "r3",
      name: "BTC 进入观察区间",
      coin: "BTC",
      type: "level",
      direction: "range",
      lower: "97000",
      upper: "98000",
      instant: false,
      mode: "normal",
      life: "paused",
    },
    {
      id: "r5",
      name: "ETH 15 分钟急跌",
      coin: "ETH",
      type: "move",
      window: "900",
      down: "2",
      up: "",
      cooldown: "60",
      mode: "normal",
      life: "active",
      reference: 3500,
    },
    {
      id: "r4",
      name: "BTC 上穿 98,000",
      coin: "BTC",
      type: "level",
      direction: "up",
      target: "98000",
      mode: "normal",
      life: "completed",
    },
  ];

  const events = [
    {
      id: "evt-01",
      title: "BTC 上穿 98,000 USDT",
      snapshot: { ...rules[4] },
      crossing: { previous: 97980, current: 98020 },
      evidence: [
        ["前一笔", "97,980.0"],
        ["触发价", "98,020.0"],
      ],
      time: "2026-12-19 12:42:16",
      evidenceText: "上一笔低于 98,000 USDT，当前成交达到或高于阈值。",
      delivery: "渠道已接收",
      kind: "live",
    },
    {
      id: "evt-02",
      title: "ETH 5 分钟下跌 2.13%",
      snapshot: { ...rules[1] },
      evidence: [
        ["滚动基准", "3,500.00"],
        ["触发价", "3,425.45"],
        ["实际跌幅", "−2.13%", "negative"],
        ["滚动窗口", "5 分钟"],
      ],
      time: "2026-12-19 10:03:48",
      evidenceText: "基准取窗口起点或此前最近的有效成交。",
      delivery: "结果未知",
      kind: "warn",
    },
    {
      id: "evt-test",
      title: "Bark 普通通知测试",
      snapshot: null,
      evidence: [],
      time: "2026-12-19 09:10:00",
      evidenceText: "该事件由测试请求产生。",
      delivery: "渠道已接收",
      kind: "live",
    },
  ];

  const fresh = () => ({
    type: "level",
    coin: "BTC",
    name: "",
    direction: "up",
    target: "",
    lower: "",
    upper: "",
    instant: false,
    window: "300",
    up: "",
    down: "",
    cooldown: "60",
    mode: "normal",
    life: "active",
  });
  let draft = fresh(),
    editId = null,
    reused = "",
    errors = {};
  const flags = { coin: "", type: "", life: "", event: "" };
  let eventId = events.some((x) => "#" + x.id === location.hash)
    ? location.hash.slice(1)
    : "evt-01";
  let seq = 6,
    sim = "normal",
    result = null;
  let cvdDir = "bottom",
    cvdPeriod = "15",
    cvdState = "pending",
    cvdSuspect = false;
  let toastTimer;

  /* ================= 5. 业务计算逻辑 ================= */
  const summary = (r) => {
    if (r.type === "level") {
      if (r.direction === "range") {
        return `${r.coin} 首次成交进入 ${money(r.lower)}–${money(r.upper)} USDT（含边界）时提醒一次。${r.instant ? "启用时已在区间内也提醒。" : ""}`;
      }
      return `${r.coin} 最新成交价${r.direction === "up" ? "上穿 " : "下穿 "}${money(r.target)} USDT 时提醒一次。`;
    }
    const parts = [r.up && `上涨 ${r.up}%`, r.down && `下跌 ${r.down}%`].filter(
      Boolean,
    );
    return `${r.coin} 在滚动 ${r.window || "—"} 秒内${parts.join("或") || "达到设定涨跌幅"}时提醒，同方向冷却 ${r.cooldown || "0"} 秒。`;
  };

  const mark = (r) => {
    const m = markets[r.coin];
    if (!m.price) return pill("数据不可用", "bad");
    if (r.life !== "active") return pill("未运行", "");
    return r.warming ? pill("预热中", "warn") : pill("监控中", "live");
  };

  const distance = (r) => {
    const m = markets[r.coin],
      p = m.price;
    if (p == null) return "当前价不可用";
    const price = "当前 " + moneyFor(p, m);
    if (r.life === "completed") return price;
    if (r.type === "move") {
      if (r.warming && r.life === "active") return `${price} · 窗口预热中`;
      if (!r.reference || r.life !== "active")
        return `${price} · 暂无可比较窗口`;
      const move = (p / r.reference - 1) * 100;
      const gaps = [];
      if (r.up)
        gaps.push(
          move >= Number(r.up)
            ? "已在上涨阈值外"
            : `距上涨阈值 ${(Number(r.up) - move).toFixed(2)} 个百分点`,
        );
      if (r.down)
        gaps.push(
          move <= -Number(r.down)
            ? "已在下跌阈值外"
            : `距下跌阈值 ${(move + Number(r.down)).toFixed(2)} 个百分点`,
        );
      return `${price} · 窗口 ${pct(move)} · ${gaps.join(" / ")}`;
    }
    if (r.direction === "range") {
      if (p >= Number(r.lower) && p <= Number(r.upper))
        return `${price} · 当前在区间内`;
      const edge = Number(p < Number(r.lower) ? r.lower : r.upper);
      return `${price} · 距区间 ${pct((edge / p - 1) * 100)}`;
    }
    if (
      (r.direction === "up" && p >= Number(r.target)) ||
      (r.direction === "down" && p <= Number(r.target))
    ) {
      return `${price} · 已在目标侧`;
    }
    return `${price} · 距阈值 ${pct((Number(r.target) / p - 1) * 100)}`;
  };

  const coinMarks = {
    BTC: `<circle cx="12" cy="12" r="12" fill="#f7931a"/><path fill="#fff" fill-rule="evenodd" d="M11.50 4.22L12.81 4.53L12.28 6.56L12.66 6.75L13.38 6.88L13.88 4.81L15.16 5.09L14.66 7.28L16.50 8.22L17.00 8.78L17.31 9.75L17.19 10.75L16.91 11.38L16.28 11.97L15.62 12.19L16.56 12.94L16.97 13.72L17.00 14.72L16.56 16.00L16.00 16.72L15.09 17.22L13.66 17.38L12.16 17.19L11.62 19.34L10.34 19.03L10.88 16.88L9.78 16.62L9.25 18.75L8.00 18.47L8.50 16.25L5.88 15.59L6.50 14.12L7.53 14.38L8.00 14.19L9.00 10.59L9.56 7.97L9.25 7.44L7.97 7.09L8.31 5.72L11.00 6.34L11.50 4.22Z M11.97 8.19L11.28 10.84L12.97 11.19L13.72 11.16L14.28 10.94L14.59 10.59L14.75 10.09L14.69 9.56L14.41 9.12L14.06 8.87L13.53 8.59L11.97 8.19Z M10.97 12.12L10.25 15.06L12.75 15.50L13.59 15.34L14.09 14.97L14.34 14.50L14.34 14.03L14.22 13.62L13.78 13.12L13.00 12.69L12.59 12.53L10.97 12.12Z"/>`,
    ETH: '<circle cx="12" cy="12" r="12" fill="#627eea"/><path d="m12 3.5-5 8.3 5 2.9 5-2.9-5-8.3Zm0 12.1-5-2.9 5 7.8 5-7.8-5 2.9Z" fill="#fff"/><path d="m12 3.5-5 8.3 5 2.9V3.5Zm0 12.1-5-2.9 5 7.8v-4.9Z" fill="#d8e0ff"/>',
    DOGE: '<circle cx="12" cy="12" r="12" fill="#c2a633"/><path d="M7 5h5.1c3.8 0 6.1 2.7 6.1 7s-2.3 7-6.1 7H7v-6H5.5v-2H7V5Zm3 3v3h4v2h-4v3h2.1c2.1 0 3.1-1.4 3.1-4s-1-4-3.1-4H10Z" fill="#fff"/>',
    SOL: '<circle cx="12" cy="12" r="12" fill="#171a2e"/><path d="M6.3 7h11.5l-2 2H4.3l2-2Zm0 4h11.5l2 2H8.3l-2-2Zm0 4h11.5l-2 2H4.3l2-2Z" fill="#a78bfa"/><path d="M6.3 7h11.5l-2 2H4.3l2-2Zm12 4 1.5 1.5-1.5.5H8.3l-2-2h12Zm-12 4h11.5l-2 2H4.3l2-2Z" fill="#55e6c1"/>',
    BNB: '<circle cx="12" cy="12" r="12" fill="#f0b90b"/><path d="m12 4.1 2.3 2.3L12 8.7 9.7 6.4 12 4.1Zm-4.2 4.2 2.3 2.3-2.3 2.3-2.3-2.3 2.3-2.3Zm8.4 0 2.3 2.3-2.3 2.3-2.3-2.3 2.3-2.3ZM12 12.5l2.3 2.3-2.3 2.3-2.3-2.3 2.3-2.3Zm0-1.2 1.7 1.7-1.7 1.7-1.7-1.7 1.7-1.7Z" fill="#fff"/>',
  };
  const coinBadge = (coin) =>
    `<span class="coin coin-${coin.toLowerCase()}" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false">${coinMarks[coin] || '<circle cx="12" cy="12" r="12" fill="#68758a"/><text x="12" y="16" text-anchor="middle" font-size="11" font-weight="700" fill="white">' + esc(coin[0]) + '</text>'}</svg></span>`;

  /* ================= 6. 视图渲染模块 ================= */
  function marketStrip() {
    const quotes = ["BTC", "ETH"]
      .map(
        (coin) =>
          `<div class="market-quote">${coinBadge(coin)}<div class="market-quote-copy"><span>${coin}USDT</span><strong class="num">${moneyFor(markets[coin].price, markets[coin])}<small>USDT</small></strong></div></div>`,
      )
      .join("");
    return `<section class="market-strip" aria-label="模拟行情摘要">${quotes}<div class="market-source"><div>${pill("2 个模拟盘口可用", "live")}<p>Binance USDT 永续最新成交价</p></div><a href="${files.ops}${workspace ? "" : "?view=boards"}">查看数据健康</a></div></section>`;
  }

  function coreRules() {
    const filter = (key, label, items) =>
      `<select data-filter="${key}" aria-label="${label}">${opts(items, flags[key])}</select>`;
    const list = rules.filter(
      (r) =>
        (!flags.coin || r.coin === flags.coin) &&
        (!flags.type || r.type === flags.type) &&
        (!flags.life || r.life === flags.life),
    );
    const rows = list
      .map(
        (r) => `
      <tr>
        <td>
          <div class="rule-identity">
            ${coinBadge(r.coin)}
            <div>
              <button class="rule-name" type="button" data-action="${r.life === "completed" ? "copy-rule" : "edit-rule"}" data-id="${r.id}"${r.life === "completed" ? ' title="基于已完成规则新建"' : ""}>${esc(r.name)}</button>
              <p class="rule-meta num">${esc(distance(r))}</p>
            </div>
          </div>
        </td>
        <td>
          ${
            r.life === "completed"
              ? pill("已完成", "", false)
              : `<button class="toggle" type="button" role="switch" aria-checked="${r.life === "active"}" aria-label="${esc(r.name)}" data-action="toggle" data-id="${r.id}"><span class="track" aria-hidden="true"><span class="thumb"></span></span><span aria-hidden="true">${r.life === "active" ? "启用" : "暂停"}</span></button>`
          }
        </td>
        <td>${mark(r)}</td>
      </tr>
    `,
      )
      .join("");

    return (
      headline(
        "预警规则",
        workspace ? "Binance USDT 永续最新成交价" : "",
        btn("新建规则", "new", { cls: "primary small", icon: "plus" }),
      ) +
      (workspace ? marketStrip() : "") +
      `<div class="filter-bar"><div class="filters">${filter("coin", "筛选币种", [["", "全部币种"], ...Object.keys(markets).map((c) => [c, c])])}${filter(
        "type",
        "筛选类型",
        [
          ["", "全部类型"],
          ["level", "到价"],
          ["move", "急涨急跌"],
        ],
      )}${filter("life", "筛选生命周期", [
        ["", "全部状态"],
        ["active", "启用"],
        ["paused", "暂停"],
        ["completed", "已完成"],
      ])}</div><span class="rule-count num" aria-live="polite">${list.length} 条规则</span></div>` +
      (rows
        ? `<table class="rule-table"><thead><tr><th scope="col">规则与现价</th><th scope="col">生命周期</th><th scope="col">运行状态</th></tr></thead><tbody>${rows}</tbody></table>`
        : `<div class="empty"><p>没有符合条件的规则。</p>${btn("清除筛选", "reset-filters", { cls: "outline small" })}</div>`) +
      `<div class="rule-foot"><p class="sub">偏离度随现价变化。到达目标侧仍需满足穿越条件。</p>${workspace ? "" : btn("演示登录", "login", { cls: "ghost small" })}</div>`
    );
  }

  function input(key, label, placeholder = "", read = false) {
    const err = errors[key];
    return `<label class="field">${esc(label)}<input data-field="${key}" ${key === "name" ? 'maxlength="80"' : 'inputmode="decimal"'} value="${esc(draft[key])}" placeholder="${esc(placeholder)}"${read ? " readonly" : ""}${err ? ` aria-invalid="true" aria-describedby="err-${key}"` : ""}>${err ? `<span class="field-error" id="err-${key}">${esc(err)}</span>` : ""}</label>`;
  }

  function quote() {
    const m = markets[draft.coin];
    if (m.price == null)
      return `<p class="helper">当前价不可用。${esc(m.reason)}</p>`;
    const shortcuts =
      draft.direction === "range"
        ? ""
        : `<span class="wrap">${btn("现价", "fill-price", { cls: "outline small" })}${btn("+1%", "plus-price", { cls: "outline small" })}${btn("−1%", "minus-price", { cls: "outline small" })}</span>`;
    return `<div class="quote"><div><span>模拟现价</span><strong class="value num">${moneyFor(m.price, m)} USDT</strong><small class="num">最小价格变动 ${1 / 10 ** m.digits} USDT</small></div>${shortcuts}</div>`;
  }

  function editor() {
    const labels = { level: "到价", move: "急涨急跌" };
    const marketItems = Object.entries(markets).map(([c, m]) => [
      c,
      `${c}USDT${m.price === null ? " · 待验证" : ""}`,
      m.price === null,
    ]);
    let spec = "";
    if (draft.type === "level") {
      spec = select(
        "触发条件",
        "direction",
        [
          ["up", "上穿目标价"],
          ["down", "下穿目标价"],
          ["range", "首次进入区间"],
        ],
        draft.direction,
      );
      spec +=
        draft.direction === "range"
          ? `<div class="split">${input("lower", "区间下限", "例如 97000")}${input("upper", "区间上限", "例如 98000")}</div>${quote()}<label class="check"><input type="checkbox" data-field="instant"${draft.instant ? " checked" : ""}>启用时若已在区间内，立即提醒一次</label>`
          : `<div class="price-entry">${input("target", "目标价（USDT）", "例如 100000")}${quote()}</div>`;
    } else {
      spec = `<div class="split">${input("window", "滚动窗口（秒）", "60–3600")}${input("cooldown", "同方向冷却（秒）", "0–3600")}</div><div class="split">${input("up", "上涨阈值（%）", "留空即关闭")}${input("down", "下跌阈值（%）", "留空即关闭")}</div><p class="helper">至少开启一个方向。创建或恢复后，先等连续数据预热。</p>`;
    }
    const market = editId
      ? `<label class="field">盘口<input value="${esc(draft.coin + "USDT")}" readonly><small>已保存规则的盘口与类型固定。</small></label>`
      : select("盘口", "coin", marketItems, draft.coin);

    return (
      headline(
        editId ? "编辑规则" : "新建规则",
        reused
          ? "已带入事件发生时的规则条件。保存后创建独立规则。"
          : "设置触发条件和 Bark 通知方式。",
      ) +
      (editId
        ? `<div class="wrap spaced">${pill(labels[draft.type], "blue", false)}</div>`
        : segment(
            "规则类型",
            [
              ["type-level", "到价"],
              ["type-move", "急涨急跌"],
            ],
            "type-" + draft.type,
          )) +
      `<form id="editor-form" novalidate><div class="fields"><div class="rule-fields-head">${input("name", "规则名称", "例如 BTC 上穿 100,000")}${market}</div>${spec}${select(
        "Bark 通知",
        "mode",
        [
          ["normal", "普通通知"],
          ["ring", "响铃 · 真机效果待验证"],
        ],
        draft.mode,
      )}</div><div class="preview" aria-live="polite"><div class="note"><strong>触发预览</strong><span id="preview-text">${esc(summary(draft))}</span></div></div><div class="actions form-actions">${workspace ? btn("取消", "view-rules", { cls: "outline" }) : btn("返回规则", "return-rules", { cls: "outline compact-only" }) + btn("清空表单", "new", { cls: "outline wide-only" })}<button class="btn primary" type="submit">${editId ? "保存修改" : "创建规则"}</button></div></form>`
    );
  }

  function crossingGraphic(entry) {
    const { previous, current } = entry.crossing;
    const target = Number(entry.snapshot.target);
    const low = Math.min(previous, current, target);
    const high = Math.max(previous, current, target);
    const x = (value) =>
      high === low ? 160 : 34 + ((value - low) / (high - low)) * 252;
    const from = x(previous),
      to = x(current),
      threshold = x(target);
    return `<figure class="crossing"><figcaption><span>穿越目标价</span><strong class="num">${money(entry.snapshot.target)} USDT</strong></figcaption><svg viewBox="0 0 320 42" preserveAspectRatio="none" aria-hidden="true"><path d="M8 24H312" class="axis-base"/><path d="M${from} 24H${to}" class="axis-cross"/><path d="M${threshold} 4v36" class="axis-trigger"/><circle cx="${from}" cy="24" r="5" class="axis-start"/><circle cx="${to}" cy="24" r="6" class="axis-end"/></svg><div class="crossing-prices">${entry.evidence.map(([label, value]) => `<div><span>${esc(label)}</span><strong class="num">${esc(value)}</strong></div>`).join("")}</div></figure>`;
  }

  function eventPanel(mode = "both") {
    const entry = events.find((e) => e.id === eventId) || events[0];
    const list = events.filter(
      (e) =>
        !flags.event || (flags.event === "test" ? !e.snapshot : e.snapshot),
    );
    const listHtml =
      headline("触发记录", workspace ? "所有时间均为 UTC" : "") +
      `<div id="event-list">${select(
        "事件类型",
        "event",
        [
          ["", "全部事件"],
          ["market", "行情触发"],
          ["test", "通知测试"],
        ],
        flags.event,
        "data-filter",
      )}<div class="event-list">${list.length ? list.map((e) => `<button type="button" class="event-item" data-action="event" data-id="${e.id}" aria-pressed="${e.id === entry.id}"><span class="event-item-main">${esc(e.title)}<small class="num">${esc(e.time.slice(11, 16))} UTC</small></span>${icon("arrow", 13)}</button>`).join("") : '<p class="empty">没有匹配事件。</p>'}</div></div>`;

    const tag = entry.snapshot
      ? entry.snapshot.type === "move"
        ? "急涨急跌"
        : "到价预警"
      : "通知测试";
    const proof = entry.crossing
      ? crossingGraphic(entry)
      : entry.evidence.length
        ? `<div class="evidence">${entry.evidence.map((x) => metric(...x)).join("")}</div>`
        : "";
    const time = entry.time.replace(" ", "T") + "Z";
    const titleTag = workspace ? "h1" : "h4";
    const detail = `<article class="phone" id="event-detail" aria-labelledby="event-title"><div class="phone-body"><div class="event-context">${workspace ? btn("事件列表", "view-events", { cls: "ghost small", icon: "back" }) : btn("事件列表", "return-event-list", { cls: "ghost small", icon: "back" })}${pill(tag, "blue", false)}</div><${titleTag} class="event-title" id="event-title" tabindex="-1">${esc(entry.title)}</${titleTag}>${proof}<p class="event-reason">${esc(entry.evidenceText)}</p><div class="event-facts"><div><span>触发时间</span><time datetime="${esc(time)}">${esc(entry.time)} UTC</time></div><div><span>Bark 通知</span>${pill(entry.delivery, entry.kind)}</div></div><details><summary>${entry.snapshot ? "触发时的规则与通知说明" : "通知说明"}</summary>${entry.snapshot ? `<p>${esc(summary(entry.snapshot))}</p>` : "<p>测试通知没有行情证据或规则快照。</p>"}<p>渠道已接收表示 Bark 接受请求。手机实际收件和响铃须单独验证。</p></details></div>${entry.snapshot ? `<div class="phone-action">${btn("看 K 线", "open-chart", { cls: "outline", icon: "chart" })}${btn("基于此规则再建一条", "reuse", { cls: "primary", icon: "copy" })}</div>` : ""}</article>`;

    return mode === "list"
      ? listHtml
      : mode === "detail"
        ? detail
        : `<div class="event-records">${listHtml}</div>${detail}`;
  }

  function core() {
    return (
      board("rule-board", "01 · 管理规则", coreRules()) +
      board("editor-board", "02 · 设置触发条件", editor()) +
      board("event-board", "03 · 查看提醒与证据", eventPanel())
    );
  }

  const opsLabels = {
    normal: "连接正常",
    gap: "断线",
    warm: "重连预热",
    stale: "行情陈旧",
  };
  function ops(preview = false) {
    const healthCase = {
      normal: ["实时", "live", "最近成交 2 秒前"],
      gap: ["断线", "bad", "连接中断，旧基准已失效"],
      warm: ["实时", "live", "行情已恢复，滚动规则预热中"],
      stale: ["行情陈旧", "warn", "超过 10 秒未收到有效成交"],
    }[sim];

    const states = {
      normal: ["正在监控", "到价和已预热的涨跌规则正常判断。", ""],
      gap: [
        "数据不可用",
        "规则保留原生命周期。行情恢复前停止判断，缺口两侧的成交不配对。",
        "error",
      ],
      warm: [
        "急涨急跌预热中",
        "到价规则用首笔新鲜成交建立基准。急涨急跌等待连续窗口，已有越线行情不会补报。",
        "warning",
      ],
      stale: [
        "行情已陈旧",
        "历史成交仍可查看。行情重新有效后，会重新建立规则基准。",
        "warning",
      ],
    }[sim];

    const data = `<div class="data-list">${Object.entries(markets)
      .map(([coin, m]) => {
        const [label, color, reason] =
          coin === "BTC"
            ? healthCase
            : coin === "ETH"
              ? ["实时", "live", "最近成交 3 秒前"]
              : ["未验证", "", m.reason];
        return `<div class="data-row"><div class="between"><strong>${coin}USDT</strong>${pill(label, color)}</div><p class="sub num">${esc(m.price == null ? "—" : moneyFor(m.price, m) + " USDT")} · ${esc(reason)}</p></div>`;
      })
      .join("")}</div>`;

    const health =
      headline("数据健康", "Binance USDT 永续 · 按盘口查看") +
      `<div class="filters">${select("BTC 模拟状态", "scenario", Object.entries(opsLabels), sim, "data-ops")}</div>${data}`;

    const sendStatus = result
      ? `<div class="spaced" aria-live="polite">${note(`${result.mode} · ${result.label}`, result.description, result.cls)}</div>`
      : '<p class="sub spaced">选择一个模式后，测试事件进入通知队列。</p>';

    const push =
      headline("Bark 通知测试", "普通通知和约 30 秒响铃分别验收") +
      note(
        "这是模拟发送",
        "真实设备密钥仅在服务端配置，原型不接收密钥，也不会发送到 iPhone。",
      ) +
      `<div class="actions">${btn("测试普通通知", "test-normal", { cls: "primary", icon: "bell" })}${btn("测试响铃", "test-ring", { cls: "outline", icon: "bell" })}</div>${sendStatus}` +
      (result
        ? `<div class="actions">${btn("模拟渠道接收", "result-accept", { cls: "outline small" })}${btn("模拟超时", "result-timeout", { cls: "outline small" })}</div>`
        : "") +
      '<div class="timeline"><div><strong>请求进入队列</strong>状态可显示待发送、发送中、渠道已接收、失败或结果未知。</div><div><strong>手机端检查</strong>锁屏收件、静音及专注模式的响铃效果需用真机记录。</div></div>';

    const status =
      headline("异常与恢复", "演示 BTC 状态对应的界面文案") +
      note(...states) +
      '<div class="timeline"><div><strong>规则版本冲突</strong>保留当前输入。读取最新版本后，由用户决定是否继续修改。</div><div><strong>目标价格式错误</strong>在字段旁显示可用价格步长，保留已填写的其他内容。</div><div><strong>会话已过期</strong>登录后返回刚打开的 Bark 事件。</div></div>' +
      `<div class="actions">${btn("演示版本冲突", "conflict", { cls: "outline small" })}${btn("演示会话过期", "expired", { cls: "outline small" })}</div>`;

    if (preview) return {
      "health-board": health, "notify-board": push, "recovery-board": status,
    }[activePanel];
    return (
      board("health-board", "01 · 盘口连接", health) +
      board("notify-board", "02 · 手机通知", push) +
      board("recovery-board", "03 · 断线与恢复", status)
    );
  }

  function cvdChart(dir) {
    const bottom = dir === "bottom";
    const p = bottom
      ? "15,23 49,46 75,31 110,38 150,63 182,41 220,47 270,22"
      : "15,58 49,34 75,46 110,40 150,18 182,38 220,33 270,62";
    const c = bottom
      ? "15,92 49,121 75,106 110,101 150,109 182,96 220,103 270,88"
      : "15,120 49,89 75,107 110,104 150,99 182,112 220,107 270,120";
    return `<svg class="chart" viewBox="0 0 285 143" role="img" aria-label="${bottom ? "示意图，价格新低，CVD 抬高" : "示意图，价格新高，CVD 降低"}"><path d="M12 74h261m-224-60v115m101-115v115" stroke="var(--line)" stroke-dasharray="4 3"/><polyline points="${p}" fill="none" stroke="var(--primary)" stroke-width="2.5"/><polyline points="${c}" fill="none" stroke="${bottom ? "var(--green)" : "var(--red)"}" stroke-width="2.5"/><text x="16" y="17" fill="var(--muted)" font-size="10">价格</text><text x="16" y="86" fill="var(--muted)" font-size="10">CVD</text></svg>`;
  }

  function cvd(preview = false) {
    const direction = cvdDir === "bottom" ? "底背离" : "顶背离";
    const period = { 15: "15 分钟", 60: "1 小时", 240: "4 小时" }[cvdPeriod];
    const wait = { 15: "30 分钟", 60: "2 小时", 240: "8 小时" }[cvdPeriod];

    const coverage =
      headline("信号概览", "聚合永续 CVD · 后续设计") +
      pill("未纳入 v1", "blue") +
      cvdChart(cvdDir) +
      note(
        direction,
        cvdDir === "bottom"
          ? "价格形成更低的低点，同期聚合 CVD 形成更高的低点。"
          : "价格形成更高的高点，同期聚合 CVD 形成更低的低点。",
      ) +
      '<p class="sub spaced">价格波段采用 Binance 同周期 K 线。多交易所永续成交按 USDT 名义额归一。</p>';

    const form =
      headline("规则设计", "配置仅用于演示，不会保存或发送通知") +
      segment(
        "背离方向",
        [
          ["cvd-bottom", "底背离"],
          ["cvd-top", "顶背离"],
        ],
        "cvd-" + cvdDir,
      ) +
      select(
        "观察周期",
        "period",
        [
          ["15", "15 分钟"],
          ["60", "1 小时"],
          ["240", "4 小时"],
        ],
        cvdPeriod,
        "data-cvd",
      ) +
      `<div class="evidence">${metric("左右各取", "2 根已收盘 K 线")}${metric("两波段间距", "3–30 根")}</div><label class="check spaced"><input type="checkbox" data-cvd="suspect"${cvdSuspect ? " checked" : ""}>启用疑似信号提醒（默认关闭）</label><div class="preview">${note("配置预览", `${period} ${direction}。候选 K 线收盘后等待 ${wait}。${cvdSuspect ? "此演示已开启疑似提醒。" : "疑似提醒维持关闭。"}`)}</div>`;

    const signals = {
      pending: ["待确认", `候选 K 线收盘后还需等待 ${wait}。`, "warning"],
      confirmed: [
        "已确认",
        "示意中两个波段及对应 CVD 值已具备连续数据条件。",
        "",
      ],
      gap: [
        "数据缺口 · 暂停",
        "交易所掉线、数据缺口或覆盖版本变化时暂停判断。",
        "error",
      ],
    };

    const evidence =
      headline("事件证据设计", "同一波段对只记录一次") +
      select(
        "演示信号状态",
        "state",
        [
          ["pending", "待确认"],
          ["confirmed", "已确认"],
          ["gap", "数据缺口"],
        ],
        cvdState,
        "data-cvd",
      ) +
      `<div class="spaced">${note(...signals[cvdState])}</div><div class="evidence">${metric("价格波段", cvdDir === "bottom" ? "99,200 → 98,730" : "99,200 → 99,730")}${metric("同期聚合 CVD", cvdDir === "bottom" ? "−42M → −30M" : "42M → 30M")}</div><p class="sub">数值为示意，两次采样与对应 K 线收盘对齐。覆盖不完整时不据此发出信号。</p>`;

    if (preview) return {
      "cvd-overview": coverage, "cvd-rule": form, "cvd-evidence": evidence,
    }[activePanel];
    return (
      board("cvd-overview", "01 · 理解信号", coverage) +
      board("cvd-rule", "02 · 设置背离条件", form) +
      board("cvd-evidence", "03 · 查看确认依据", evidence)
    );
  }

  function panelNav() {
    return `<div class="panel-switch" role="tablist" aria-label="当前分册的面板">${panels[page].map(([id, label, symbol]) =>
      `<button type="button" role="tab" id="tab-${id}" aria-controls="${id}" data-action="select-panel" data-id="${id}">${icon(symbol, 17)}<span>${label}</span></button>`
    ).join("")}</div>`;
  }

  function syncPanels() {
    const boards = document.querySelector("#boards");
    boards.dataset.activePanel = activePanel;
    boards.dataset.eventView = eventView;
    for (const [id] of panels[page]) {
      const selected = activePanel === id;
      const tab = document.getElementById(`tab-${id}`);
      const panel = document.getElementById(id);
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panel.hidden = compact.matches && !selected;
      if (compact.matches) {
        panel.setAttribute("role", "tabpanel");
        panel.setAttribute("aria-labelledby", tab.id);
      } else {
        panel.removeAttribute("role");
        panel.setAttribute("aria-labelledby", id + "-title");
      }
    }
  }

  function switchPanel(id, focusSelector, resetScroll = true) {
    activePanel = id;
    syncPanels();
    const board = document.getElementById(id);
    const target = focusSelector && board.querySelector(focusSelector);
    (target || board).focus({ preventScroll: true });
    if (resetScroll) window.scrollTo({ top: 0, behavior: "instant" });
  }

  function workspaceContent() {
    if (page !== "core") return { ops, cvd }[page](true);
    if (view === "detail") return eventPanel("detail");
    if (view === "editor")
      return `<div class="work-back">${btn("返回规则列表", "view-rules", { cls: "ghost", icon: "back" })}</div>${editor()}`;
    if (view === "events") return eventPanel("list");
    return coreRules();
  }

  function workspaceNav() {
    return [
      ["rules", "规则", "list"],
      ["events", "事件", "clock"],
      ["ops", "运行状态", "pulse"],
    ]
      .map(([v, label, i]) =>
        page !== "core" || v === "ops"
          ? `<a href="${v === "ops" ? files.ops : files.core + (v === "events" ? "?screen=events" : "")}"${page === "ops" && v === "ops" ? ' aria-current="page"' : ""}>${icon(i)} ${label}</a>`
          : `<button type="button" data-action="view-${v}" ${(v === "rules" && view === "editor") || (v === "events" && view === "detail") || v === view ? 'aria-current="page"' : ""}>${icon(i)} ${label}</button>`,
      )
      .join("");
  }

  function previewControls() {
    return `<aside class="preview-controls" aria-label="原型预览工具"><div class="preview-controls-inner"><span class="preview-indicator" aria-hidden="true"></span><div class="preview-caption"><strong>${page === "cvd" ? "后续功能预览" : "系统界面预览"}</strong><span>模拟数据</span></div><a href="${files[page]}?view=boards">查看原型画板</a></div></aside>`;
  }

  function previewSectionNav() {
    if (page === "core") return "";
    return `<nav class="preview-section-nav" aria-label="${page === "ops" ? "运行状态页面" : "CVD 后续设计页面"}">${panels[page].map(([id, label, symbol]) =>
      `<button type="button" data-action="preview-section" data-id="${id}"${activePanel === id ? ' aria-current="page"' : ""}>${icon(symbol, 17)}${label}</button>`
    ).join("")}</nav>`;
  }

  /* ================= 7. 渲染与交互控制 ================= */
  function render() {
    if (workspace) {
      document.body.classList.add("workspace");
      document.body.dataset.mode = "system";
      app.innerHTML = `${previewControls()}<div class="product-ui" role="region" aria-label="系统界面区域"><header class="top"><div class="top-inner"><a class="brand" href="${files.core}"><span class="logo">${icon("pulse", 20)}</span>行情预警</a><div class="top-right">${page === "cvd" ? pill("后续功能", "blue", false) : ""}${themeBtn()}</div></div></header><div class="work-shell"><nav class="work-nav" aria-label="系统导航">${workspaceNav()}</nav><div class="work-surface"><div id="preview-sections">${previewSectionNav()}</div><section class="work-main" id="boards">${workspaceContent()}</section></div></div></div><div id="toast" class="toast" role="status"></div><dialog id="dialog"></dialog>`;
      document.body.dataset.view = view;
      return;
    }
    document.body.dataset.mode = "boards";
    const c = copy[page];
    app.innerHTML = `<header class="top"><div class="top-inner"><a class="brand" href="${files.core}?view=boards"><span class="logo">${icon("pulse", 20)}</span>原型画板</a><div class="top-right"><nav class="nav" aria-label="原型分册">${Object.entries(
      files,
    )
      .map(
        ([k, v]) =>
          `<a href="${v}?view=boards"${page === k ? ' aria-current="page"' : ""}>${copy[k].tab}</a>`,
      )
      .join(
        "",
      )}</nav>${themeBtn()}</div></div>${panelNav()}</header><div class="shell"><aside class="board-guide" aria-label="画板阅读说明"><div><strong>原型画板 / 设计说明</strong><p>标有「系统 UI」的实线框内是产品界面示例。框外的分册导航、编号和说明只用于审阅。</p></div><a class="btn primary" href="${files[page]}">打开系统预览</a></aside><section class="page-intro"><div><h1>${c.title}</h1><p>${c.description}</p></div></section><div class="grid" id="boards">${{ core, ops, cvd }[page]()}</div><footer class="footer">原型使用模拟数据。刷新会重置操作，页面不会连接实时行情或发送通知。</footer></div><div id="toast" class="toast" role="status"></div><dialog id="dialog"></dialog>`;
    syncPanels();
  }

  function refresh(focusSelector) {
    const y = window.scrollY;
    document.querySelector("#boards").innerHTML = workspace
      ? workspaceContent()
      : { core, ops, cvd }[page]();
    if (workspace) {
      document.body.dataset.view = view;
      document.querySelector(".work-nav").innerHTML = workspaceNav();
      document.querySelector("#preview-sections").innerHTML = previewSectionNav();
    } else syncPanels();
    if (focusSelector)
      document.querySelector(focusSelector)?.focus({ preventScroll: true });
    window.scrollTo(0, y);
  }

  function goto(id, selector) {
    const el = document.getElementById(id);
    el?.scrollIntoView({ block: "start", behavior: "smooth" });
    (selector ? el?.querySelector(selector) : el)?.focus({
      preventScroll: true,
    });
  }

  function toast(message) {
    const t = document.querySelector("#toast");
    if (!t) return;
    clearTimeout(toastTimer);
    t.textContent = message;
    t.classList.add("show");
    toastTimer = setTimeout(() => t.classList.remove("show"), 2800);
  }

  function modal(kind) {
    const d = document.querySelector("#dialog");
    if (kind === "conflict") {
      d.innerHTML =
        headline("规则版本已更新", "原型会保留当前输入。", "", "h2") +
        note(
          "先查看最新版本",
          "关闭后可检查最新规则，再决定是否重新提交。",
          "warning",
        ) +
        `<div class="actions">${btn("返回", "close-modal", { cls: "primary" })}</div>`;
    } else {
      d.innerHTML =
        headline(
          kind === "expired" ? "会话已过期" : "登录",
          "仅演示界面，请勿输入真实凭据。",
          "",
          "h2",
        ) +
        '<div class="fields"><label class="field">用户名<input value="demo" readonly></label></div>' +
        `<div class="actions">${btn(kind === "expired" ? "演示登录并返回事件" : "进入演示", kind === "expired" ? "return-event" : "close-modal", { cls: "primary" })}${btn("取消", "close-modal", { cls: "outline" })}</div>`;
    }
    d.setAttribute(
      "aria-label",
      kind === "conflict"
        ? "规则版本冲突"
        : kind === "expired"
          ? "会话已过期"
          : "演示登录",
    );
    d.showModal();
  }

  function openDraft(rule, edit = false, source = "") {
    draft = rule ? { ...fresh(), ...rule } : fresh();
    editId = edit ? rule.id : null;
    reused = source;
    errors = {};
    if (rule && !edit) {
      draft.name = Array.from(rule.name).slice(0, 72).join("") + "（复用）";
      draft.life = "active";
    }
    if (workspace) {
      view = "editor";
      try {
        history.replaceState(null, "", files.core);
      } catch (_) {}
      refresh();
      window.scrollTo(0, 0);
      document
        .querySelector('[data-field="name"]')
        ?.focus({ preventScroll: true });
    } else {
      refresh();
      if (compact.matches) switchPanel("editor-board");
      else goto("editor-board", 'input[data-field="name"]');
    }
  }

  function tickOk(value, digits) {
    const s = String(value).trim();
    return (
      /^\d{1,18}(?:\.\d{1,12})?$/.test(s) &&
      Number(s) > 0 &&
      (s.split(".")[1] || "").slice(digits).replace(/0/g, "") === ""
    );
  }

  function save() {
    errors = {};
    draft.name = draft.name.trim();
    if (!draft.name || Array.from(draft.name).length > 80)
      errors.name = "请填写 1–80 字符的名称。";
    if (draft.type === "level") {
      const fields =
        draft.direction === "range" ? ["lower", "upper"] : ["target"];
      for (const k of fields) {
        draft[k] = String(draft[k]).trim();
        if (!tickOk(draft[k], markets[draft.coin].digits))
          errors[k] = "请输入大于 0 且符合盘口步长的价格。";
      }
      const scaled = (s) => {
        const [w, f = ""] = s.split(".");
        return BigInt(w + f.padEnd(12, "0"));
      };
      if (
        fields.length === 2 &&
        !errors.lower &&
        !errors.upper &&
        scaled(draft.lower) >= scaled(draft.upper)
      ) {
        errors.upper = "上限须大于下限。";
      }
    } else {
      const integer = (s, a, b) =>
        /^\d+$/.test(s) && Number(s) >= a && Number(s) <= b;
      if (!integer(draft.window, 60, 3600))
        errors.window = "请输入 60–3600 秒的整数。";
      if (!integer(draft.cooldown, 0, 3600))
        errors.cooldown = "请输入 0–3600 秒的整数。";
      if (!draft.up && !draft.down) errors.down = "至少填写一个方向。";
      for (const k of ["up", "down"]) {
        if (
          draft[k] &&
          (!/^\d+(?:\.\d{1,4})?$/.test(draft[k]) ||
            Number(draft[k]) <= 0 ||
            (k === "up" ? Number(draft[k]) > 1000 : Number(draft[k]) >= 100))
        ) {
          errors[k] =
            k === "up"
              ? "大于 0，至多 1000%，最多 4 位小数。"
              : "大于 0，小于 100%，最多 4 位小数。";
        }
      }
    }

    const invalid = Object.keys(errors)[0];
    if (invalid) {
      refresh(`[data-field="${invalid}"]`);
      document
        .querySelector(`[data-field="${invalid}"]`)
        ?.scrollIntoView({ block: "nearest" });
      return;
    }

    const existing = rules.find((x) => x.id === editId);
    const conditionKeys =
      draft.type === "level"
        ? ["direction", "target", "lower", "upper", "instant"]
        : ["window", "up", "down", "cooldown"];
    const changed =
      !existing ||
      conditionKeys.some(
        (k) => String(existing[k] ?? fresh()[k]) !== String(draft[k]),
      );
    const r = {
      ...draft,
      reference: changed ? undefined : existing?.reference,
      id: editId || "r" + seq++,
      life: existing?.life || "active",
      warming: draft.type === "move" && (changed || existing?.warming),
    };
    if (editId) rules = rules.map((x) => (x.id === editId ? r : x));
    else rules.unshift(r);

    const isEdit = Boolean(editId);
    draft = { ...r };
    editId = r.id;
    reused = "";
    flags.coin = flags.type = flags.life = "";

    if (workspace) {
      view = "rules";
      refresh(`.rule-name[data-id="${r.id}"]`);
      window.scrollTo(0, 0);
    } else {
      refresh();
      if (compact.matches)
        switchPanel("rule-board", `.rule-name[data-id="${r.id}"]`);
      else goto("rule-board", `.rule-name[data-id="${r.id}"]`);
    }
    toast(isEdit ? "规则修改已保存（本页演示）" : "已创建独立规则（本页演示）");
  }

  function showEvent(id) {
    if (!events.some((e) => e.id === id)) return;
    eventId = id;
    eventView = "detail";
    if (workspace) {
      view = "detail";
      try {
        history.replaceState(null, "", "#" + id);
      } catch (_) {}
    }
    refresh();
    if (workspace) {
      window.scrollTo(0, 0);
      document.querySelector("#event-title")?.focus({ preventScroll: true });
    } else if (compact.matches) {
      switchPanel("event-board", "#event-title");
    } else {
      goto("event-detail", "#event-title");
    }
  }

  /* ================= 8. 全局事件委托 ================= */
  app.addEventListener("input", (e) => {
    const t = e.target,
      key = t.dataset.field;
    if (!key || t.tagName === "SELECT") return;
    draft[key] = t.type === "checkbox" ? t.checked : t.value;
    const text = document.querySelector("#preview-text");
    if (text) text.textContent = summary(draft);
  });

  app.addEventListener("change", (e) => {
    const t = e.target;
    if (t.dataset.field && t.tagName === "SELECT") {
      draft[t.dataset.field] = t.value;
      errors = {};
      refresh(`[data-field="${t.dataset.field}"]`);
    } else if (t.dataset.filter) {
      flags[t.dataset.filter] = t.value;
      refresh(`[data-filter="${t.dataset.filter}"]`);
    } else if (t.dataset.ops) {
      sim = t.value;
      refresh('[data-ops="scenario"]');
    } else if (t.dataset.cvd) {
      if (t.dataset.cvd === "period") cvdPeriod = t.value;
      if (t.dataset.cvd === "state") cvdState = t.value;
      if (t.dataset.cvd === "suspect") cvdSuspect = t.checked;
      refresh(`[data-cvd="${t.dataset.cvd}"]`);
    }
  });

  app.addEventListener("submit", (e) => {
    if (e.target.id === "editor-form") {
      e.preventDefault();
      save();
    }
  });

  app.addEventListener("click", (e) => {
    const el = e.target.closest("[data-action]");
    if (!el) return;
    const a = el.dataset.action,
      id = el.dataset.id,
      r = rules.find((x) => x.id === id);

    if (a === "toggle-theme") {
      toggleTheme();
      app.querySelector('[data-action="toggle-theme"]')?.focus({ preventScroll: true });
    } else if (workspace && a === "preview-section" && id !== activePanel) {
      activePanel = id;
      refresh(`[data-action="preview-section"][data-id="${id}"]`);
      window.scrollTo({ top: 0, behavior: "instant" });
    } else if (a === "select-panel") {
      if (activePanel !== id) {
        if (id === "event-board") eventView = "list";
        activePanel = id;
        syncPanels();
        window.scrollTo({ top: 0, behavior: "instant" });
      }
    } else if (!workspace && a === "return-rules") {
      switchPanel("rule-board", '[data-action="new"]');
    } else if (!workspace && a === "return-event-list") {
      eventView = "list";
      syncPanels();
      const item = `.event-item[data-id="${eventId}"]`;
      const target = document.querySelector(item) ? item : '[data-filter="event"]';
      if (compact.matches) switchPanel("event-board", target);
      else goto("event-list", target);
    }
    else if (workspace && ["view-rules", "view-events"].includes(a)) {
      view = a === "view-rules" ? "rules" : "events";
      try {
        history.replaceState(null, "", files.core);
      } catch (_) {}
      refresh(`[data-action="${a}"]`);
      window.scrollTo(0, 0);
    } else if (a === "reset-filters") {
      flags.coin = flags.type = flags.life = "";
      refresh('[data-filter="coin"]');
    } else if (a === "new") openDraft();
    else if (a === "edit-rule" && r) openDraft(r, true);
    else if (a === "copy-rule" && r) openDraft(r, false, "规则列表");
    else if (a === "toggle" && r) {
      r.life = r.life === "active" ? "paused" : "active";
      if (r.life === "active" && r.type === "move") r.warming = true;
      refresh(`[data-action="toggle"][data-id="${id}"]`);
      toast(r.life === "active" ? "规则已启用" : "规则已暂停");
    } else if (a === "type-level" || a === "type-move") {
      draft.type = a.slice(5);
      errors = {};
      refresh(`[data-action="${a}"]`);
    } else if (["fill-price", "plus-price", "minus-price"].includes(a)) {
      const m = markets[draft.coin];
      if (m.price == null) return;
      const factor = a === "plus-price" ? 1.01 : a === "minus-price" ? 0.99 : 1;
      draft.target = (m.price * factor).toFixed(m.digits);
      delete errors.target;
      refresh('[data-field="target"]');
    } else if (a === "event") showEvent(id);
    else if (a === "open-chart")
      toast("原型演示：此处将跳转至 CoinGlass / 交易所 K 线页");
    else if (a === "reuse") {
      const entry = events.find((ev) => ev.id === eventId);
      if (entry?.snapshot) openDraft(entry.snapshot, false, entry.id);
    } else if (["login", "expired", "conflict"].includes(a)) modal(a);
    else if (a === "close-modal") document.querySelector("#dialog")?.close();
    else if (a === "return-event") location.href = files.core + "#evt-01";
    else if (a.startsWith("test-")) {
      result = {
        mode: a === "test-ring" ? "响铃测试" : "普通通知测试",
        label: "待发送",
        description: "已在原型中创建模拟测试事件。",
        cls: "",
      };
      refresh(`[data-action="${a}"]`);
    } else if (a === "result-accept" && result) {
      Object.assign(result, {
        label: "渠道已接收",
        description: "模拟 Bark 渠道接受请求。真机收件和响铃仍待验证。",
        cls: "",
      });
      refresh(`[data-action="${a}"]`);
    } else if (a === "result-timeout" && result) {
      Object.assign(result, {
        label: "结果未知",
        description: "发送请求超时，结果不明时不会自动重发。",
        cls: "warning",
      });
      refresh(`[data-action="${a}"]`);
    } else if (a === "cvd-bottom" || a === "cvd-top") {
      cvdDir = a.slice(4);
      refresh(`[data-action="${a}"]`);
    }
  });

  window.addEventListener("hashchange", () => {
    const current = location.hash.slice(1);
    if (page === "core" && events.some((x) => x.id === current)) {
      showEvent(current);
    }
  });

  app.addEventListener("keydown", (e) => {
    const tab = e.target.closest('[role="tab"]');
    if (!tab || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    const ids = panels[page].map(([id]) => id);
    const i = ids.indexOf(tab.dataset.id);
    const next = e.key === "Home" ? 0 : e.key === "End" ? ids.length - 1 :
      (i + (e.key === "ArrowLeft" ? -1 : 1) + ids.length) % ids.length;
    const button = document.getElementById(`tab-${ids[next]}`);
    e.preventDefault();
    button.focus();
    button.click();
  });

  compact.addEventListener("change", () => {
    if (workspace) return;
    const focusedBoard = document.activeElement?.closest(".board");
    if (compact.matches && focusedBoard && focusedBoard.id !== activePanel)
      activePanel = focusedBoard.id;
    syncPanels();
  });

  render();
  if (typeof ResizeObserver === "function") {
    const topBar = app.querySelector(".top");
    const updateTopBarHeight = () =>
      document.documentElement.style.setProperty(
        "--top-bar-height",
        Math.ceil(topBar.getBoundingClientRect().height) + "px",
      );
    new ResizeObserver(updateTopBarHeight).observe(topBar);
    updateTopBarHeight();
  }
  if (workspace && eventHash) {
    requestAnimationFrame(() => {
      window.scrollTo(0, 0);
      document.querySelector("#event-title")?.focus({ preventScroll: true });
    });
  }
})();
