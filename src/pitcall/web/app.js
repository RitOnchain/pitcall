/* Pitcall cockpit. No framework, no build step, nothing from the network.
   The server sends events over one WebSocket; this file draws them. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const token = document.querySelector('meta[name="pitcall-token"]').content;
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };
  const button = (cls, text, onClick) => {
    const b = el("button", cls, text);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  };

  // ---------------------------------------------------------------- numbers
  const fmt = {
    price(x) {
      const a = Math.abs(x);
      const d = a >= 10000 ? 0 : a >= 100 ? 2 : a >= 1 ? 3 : 4;
      return x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
    },
    qty(x) {
      const a = Math.abs(x);
      if (a >= 1000) return x.toLocaleString("en-US", { maximumFractionDigits: 0 });
      return String(parseFloat(x.toFixed(5)));
    },
    usd(x) {
      const a = Math.abs(x);
      const body = a.toLocaleString("en-US", a >= 1000 ? { maximumFractionDigits: 0 } : { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      return (x < 0 ? "-$" : "$") + body;
    },
    pct(x, digits = 2) { return parseFloat(x.toFixed(digits)) + "%"; },
    signedPct(x) { return (x >= 0 ? "+" : "") + x.toFixed(2) + "%"; },
    r(x) { const v = Math.abs(x) < 0.05 ? 0 : x; return (v > 0 ? "+" : "") + v.toFixed(1) + "R"; },
    num(x) { return String(parseFloat(x.toFixed(1))); },
    base(symbol) { return symbol.split("/")[0]; },
  };
  const sentence = (text) => {
    if (!text) return "";
    const t = text.charAt(0).toUpperCase() + text.slice(1);
    return /[.!?]$/.test(t) ? t : t + ".";
  };

  // ---------------------------------------------------------------- state
  const S = {
    ws: null,
    state: null,        // the last account snapshot
    chart: null,        // { symbol, bars, price, entry, stop, target, side, simulated }
    forming: null,      // the bar still forming, built from ticks
    card: null,         // what is happening now
    nudge: null,        // something Pitcall said unprompted
    heard: null,        // words just heard, before we know what they were
    earlier: [],
    sttName: "",
    talking: false,
    demo: false,
  };

  // ---------------------------------------------------------------- socket
  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws?token=${encodeURIComponent(token)}`);
    S.ws = ws;
    ws.onmessage = (m) => { try { handle(JSON.parse(m.data)); } catch (e) { console.error(e); } };
    ws.onclose = () => {
      $("status-text").textContent = "Disconnected. Is Pitcall still running?";
      $("status-dot").className = "dot";
      setTimeout(connect, 1500);
    };
  }

  function send(text, source) {
    text = (text || "").trim();
    if (!text || !S.ws || S.ws.readyState !== 1) return;
    S.ws.send(JSON.stringify({ type: "say", text, source: source || "text" }));
  }

  function startCard() {
    if (S.heard === null) return;
    if (S.card) archive(S.card);
    S.card = { heard: S.heard, brief: null, verdict: null, stage: null, confirming: false, fill: null, reply: "", error: "" };
    S.nudge = null;
    S.heard = null;
  }

  function handle(ev) {
    switch (ev.type) {
      case "hello":
        S.sttName = ev.stt || "";
        if (ev.note) showBanner("note", ev.note);
        applyState(ev.state);
        voiceNote();
        renderNow();
        renderEarlier();
        break;
      case "state": applyState(ev); break;
      case "heard": S.heard = ev.text; break;
      case "command": {
        const answer = ev.line === "confirm" || ev.line === "cancel";
        if (answer && S.card && S.card.confirming) { S.heard = null; S.card.confirming = false; S.card.answer = ev.line; }
        else startCard();
        if (S.card) S.card.line = ev.line;
        if (S.card) S.card.origin = ev.origin;
        renderNow();
        break;
      }
      case "brief":
        startCard();
        S.card.brief = ev; S.card.verdict = null;
        S.card.stage = ev.preview ? "preview" : null;
        renderNow(); drawChart();
        break;
      case "verdict":
        startCard();
        if (S.card) {
          S.card.verdict = ev;
          S.card.stage = ev.action === "allow" ? "allowed" : ev.action === "confirm" ? "ask" : "refused";
          renderNow();
        }
        break;
      case "confirm":
        startCard();
        S.card.confirming = true;
        S.card.prompt = ev.prompt;
        renderNow();
        break;
      case "fill":
        if (ev.opens && S.card && S.card.brief) { S.card.stage = "filled"; S.card.fill = ev; S.card.confirming = false; renderNow(); }
        break;
      case "say":
        startCard();
        S.card.reply = S.card.reply && !S.card.answer ? `${S.card.reply} ${ev.text}` : ev.text;
        if (S.card.answer === "cancel") S.card.stage = "cancelled";
        renderNow(); speak(ev.text);
        break;
      case "nudge":
        S.nudge = ev;
        S.earlier.unshift({ nudge: true, title: "Pitcall", text: ev.text });
        renderNow(); renderEarlier(); speak(ev.text);
        break;
      case "error":
        startCard();
        if (S.card) { S.card.error = ev.text; renderNow(); }
        break;
      case "chartdata":
        S.chart = ev; S.forming = null;
        onPrice(ev.symbol, ev.price);
        renderQuote(); drawChart();
        break;
      case "tick": onTick(ev); break;
      default: break;
    }
  }

  function archive(card) {
    const text = card.reply || card.error || "";
    if (!card.heard && !text) return;
    S.earlier.unshift({ title: card.heard || "Pitcall", text });
    S.earlier.length = Math.min(S.earlier.length, 40);
    renderEarlier();
  }

  // ---------------------------------------------------------------- account
  function applyState(st) {
    S.state = st;
    const dot = $("status-dot");
    const parts = [];
    if (st.feed.simulated) { dot.className = "dot is-sim"; parts.push("Simulated market"); }
    else { dot.className = "dot is-live"; parts.push("Live prices"); }
    parts.push("paper account");
    if (st.model) parts.push(`model ${st.model}`);
    $("status-text").textContent = parts.join(", ");
    renderAccount(); renderCoins(); renderPositions(); renderAlerts();
    if (!st.pending && S.card && S.card.confirming) { S.card.confirming = false; renderNow(); }
  }

  function liveEquity() {
    const st = S.state;
    return st.cash + st.positions.reduce((sum, p) => sum + (p.side === "long" ? 1 : -1) * p.qty * p.price, 0);
  }

  function renderAccount() {
    const st = S.state;
    if (!st) return;
    const equity = liveEquity();
    const dayStart = st.equity / (1 + st.day_pnl_pct / 100);
    const day = dayStart > 0 ? (equity - dayStart) / dayStart * 100 : 0;
    $("acct-equity").textContent = fmt.usd(equity);
    const d = $("acct-day");
    d.textContent = fmt.signedPct(day);
    d.className = day > 0.004 ? "up" : day < -0.004 ? "down" : "";
    $("acct-risk").textContent = fmt.pct(st.open_risk_pct);
  }

  function renderCoins() {
    const st = S.state;
    const held = Object.fromEntries(st.positions.map((p) => [p.symbol, p.side]));
    $("coins").replaceChildren(...st.symbols.map((sym) => {
      const b = button(held[sym] ? `is-held ${held[sym] === "short" ? "is-short" : ""}` : "", fmt.base(sym), () => send(`show ${fmt.base(sym)}`, "button"));
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(sym === st.chart_symbol));
      return b;
    }));
  }

  function renderPositions() {
    const box = $("positions");
    const list = S.state.positions;
    if (!list.length) { box.replaceChildren(el("p", "positions-empty", "No open positions.")); return; }
    box.replaceChildren(...list.map((p) => {
      const sign = p.side === "long" ? 1 : -1;
      const pnl = (p.price - p.avg_price) * p.qty * sign;
      const r = p.r_basis > 0 ? (p.price - p.avg_price) * sign / p.r_basis : null;
      const tone = pnl >= 0 ? "up" : "down";
      const row = button(`pos ${p.side === "short" ? "is-short" : ""}`, "", () => send(`show ${fmt.base(p.symbol)}`, "button"));
      row.title = "Show on the chart";
      const cell = (cls, main, sub) => { const c = el("span", cls, main); c.append(el("small", "", sub)); return c; };
      const name = el("span", "pos-name");
      name.append(el("i"), `${p.side === "long" ? "Long" : "Short"} ${fmt.qty(p.qty)} ${fmt.base(p.symbol)}`);
      row.append(
        name,
        cell("", fmt.price(p.avg_price), "entry"),
        cell("pos-stop", p.stop === null ? "none" : fmt.price(p.stop), p.target === null ? "stop" : `stop, target ${fmt.price(p.target)}`),
        cell(tone, fmt.usd(pnl), "open profit"),
        el("span", `pos-r ${tone}`, r === null ? "" : fmt.r(r)),
      );
      return row;
    }));
  }

  // ---------------------------------------------------------------- banners
  function showBanner(kind, text, ...actions) {
    const banner = $("banner");
    if (kind === "note" && !banner.hidden) return;
    banner.className = `banner ${kind === "alert" ? "is-alert" : ""}`;
    banner.dataset.kind = kind;
    banner.hidden = false;
    banner.replaceChildren(el("span", "", text), ...actions);
    if (kind === "note") banner.append(button("pill is-soft", "Dismiss", () => { banner.hidden = true; banner.dataset.kind = ""; }));
  }

  function renderAlerts() {
    const st = S.state;
    const banner = $("banner");
    if (st.halted) showBanner("alert", `Trading is halted: ${st.halt_reason}. Nothing new will trade.`, button("pill", "Resume trading", () => send("resume", "button")));
    else if (st.limits_error) showBanner("alert", `Your risk limits file has a problem, so nothing new trades. ${st.limits_error}`);
    else if (banner.dataset.kind === "alert") { banner.hidden = true; banner.dataset.kind = ""; }
  }

  // ---------------------------------------------------------------- now
  const ICONS = {
    check: '<path d="M2.5 6.5l2.4 2.4 4.6-5.2"/>',
    warn: '<path d="M6 2.6v4.2M6 9.2v.2"/>',
    cross: '<path d="M3 3l6 6M9 3l-6 6"/>',
  };
  function icon(kind) {
    const span = el("span", "icon");
    if (ICONS[kind]) {
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 12 12");
      svg.setAttribute("fill", "none");
      svg.setAttribute("stroke", "currentColor");
      svg.setAttribute("stroke-width", "1.7");
      svg.setAttribute("stroke-linecap", "round");
      svg.setAttribute("stroke-linejoin", "round");
      svg.innerHTML = ICONS[kind];  // fixed strings above, never data
      span.append(svg);
    }
    return span;
  }
  function step(kind, title, sub, extra) {
    const cls = { check: "", warn: "is-warn", cross: "is-no", wait: "is-wait", done: "is-done" }[kind];
    const li = el("li", cls);
    li.append(icon(kind === "done" ? "check" : kind), el("b", "", title));
    if (sub) li.append(el("small", "", sub));
    if (extra) li.append(extra);
    return li;
  }
  const BADGES = { preview: ["Preview", ""], allowed: ["Allowed", "is-ok"], ask: ["Ask first", "is-ask"], refused: ["Refused", "is-no"], filled: ["Filled", "is-ok"], cancelled: ["Cancelled", ""] };

  function renderNow() {
    const box = $("now");
    const nodes = [];
    if (S.nudge) nodes.push(nudgeCard(S.nudge));
    if (!S.card) { if (!S.nudge) nodes.push(emptyCard()); }
    else if (S.card.brief) nodes.push(tradeCard(S.card));
    else nodes.push(plainCard(S.card));
    box.replaceChildren(...nodes);
  }

  function emptyCard() {
    const card = el("div", "card card-empty");
    card.append(el("p", "", "Hold Space and say a trade. Pitcall plans it, checks it against your limits and fills it."));
    const row = el("div", "actions");
    for (const t of ["buy bitcoin", "what do you think about solana", "how am I doing"]) row.append(button("pill is-soft", t, () => send(t, "button")));
    card.append(row);
    card.querySelector("p").style.margin = "0";
    return card;
  }

  function nudgeCard(n) {
    const card = el("div", "card");
    const head = el("div", "card-head");
    head.append(el("p", "card-title", "Pitcall noticed"), button("link", "Dismiss", () => { S.nudge = null; renderNow(); }));
    card.append(head, el("p", "card-sub", n.text));
    if (n.code === "one_r" && n.symbol) {
      const row = el("div", "actions");
      row.append(button("pill", "Move stop to breakeven", () => send(`breakeven on ${fmt.base(n.symbol)}`, "button")));
      card.append(row);
    }
    return card;
  }

  function plainCard(c) {
    const card = el("div", "card");
    card.append(el("p", "card-title", c.heard ? sentenceCase(c.heard) : "Pitcall"));
    if (c.reply) card.append(el("p", "card-sub", c.reply));
    if (c.error) card.append(el("p", "card-sub down", c.error));
    if (c.confirming) card.append(confirmRow());
    return card;
  }
  const sentenceCase = (t) => t.charAt(0).toUpperCase() + t.slice(1);
  const confirmRow = () => {
    const row = el("div", "actions");
    row.append(button("pill", "Confirm", () => send("confirm", "button")), button("pill is-soft", "Cancel", () => send("cancel", "button")));
    return row;
  };

  function tradeCard(c) {
    const b = c.brief;
    const long = b.direction === "long";
    const card = el("div", "card");

    const head = el("div", "card-head");
    const titles = el("div");
    titles.append(
      el("p", "card-title", `${long ? "Buy" : "Short"} ${fmt.qty(b.sizing.qty)} ${fmt.base(b.symbol)}`),
      el("p", "card-sub", `About ${fmt.usd(b.sizing.notional)}, ${fmt.pct(b.notional_pct, 0)} of the account`),
    );
    head.append(titles);
    if (c.stage && BADGES[c.stage]) head.append(el("span", `badge ${BADGES[c.stage][1]}`, BADGES[c.stage][0]));
    card.append(head);

    const figures = el("dl", "figures");
    const fig = (label, value, small) => { const w = el("div"); const dd = el("dd", "", value); dd.append(el("small", "", small)); w.append(el("dt", "", label), dd); return w; };
    figures.append(
      fig("Entry", fmt.price(c.fill ? c.fill.price : b.price), "market"),
      fig("Stop", fmt.price(b.stop), b.stop_note),
      fig("Risk", fmt.usd(b.sizing.risk_usd), `${fmt.pct(b.sizing.risk_pct)} of the account`),
    );
    card.append(figures);

    const steps = el("ol", "steps");
    if (c.heard) steps.append(step("check", `Heard “${c.heard}”`, c.origin === "model" ? `A model wrote the order: ${c.line}` : ""));
    const codes = new Set(b.warnings.map((w) => w.code));
    if (b.setup) steps.append(step(codes.has("counter_trend") ? "warn" : "check", sentence(b.setup.description), `Trend is ${b.setup.trend} on ${b.timeframe} bars`));
    else steps.append(step("check", "Not enough price history to name the setup"));
    if (b.base) {
      const base = b.base;
      if (!base.enough) {
        steps.append(step("check", base.n ? `Only ${base.n} past ${base.n === 1 ? "case" : "cases"} like this` : "No past cases like this", "Too few to mean anything."));
      } else {
        const bar = el("div", "split");
        for (const [cls, n] of [["t", base.wins], ["s", base.losses], ["o", base.timeouts]]) { const seg = el("i", cls); seg.style.width = `${n / base.n * 100}%`; bar.append(seg); }
        bar.setAttribute("role", "img");
        bar.setAttribute("aria-label", `${base.wins} reached the target first, ${base.losses} hit the stop first, ${base.timeouts} did neither`);
        steps.append(step(
          codes.has("weak_history") ? "warn" : "check",
          `${base.n} past cases with this plan`,
          `${Math.round(base.wins / base.n * 100)}% reached ${fmt.num(base.target_r)}R before the stop, ${(base.avg_r >= 0 ? "+" : "") + base.avg_r.toFixed(2)}R on average after costs. The past, not a forecast.`,
          bar,
        ));
      }
    }
    const shown = new Set(["counter_trend", "weak_history"]);
    for (const w of b.warnings) if (!shown.has(w.code)) steps.append(step("warn", sentence(w.text)));
    if (!b.warnings.length) steps.append(step("check", "Nothing stands out against it", "The stop is the plan."));
    if (b.own) steps.append(step("check", `Your own ${b.own.setup} trades: ${b.own.n}, ${b.own.wins} winners`, `${fmt.r(b.own.total_r)} in total`));

    const v = c.verdict;
    if (v) {
      const failed = v.checks.filter((x) => !x.ok);
      if (v.action === "deny") steps.append(step("cross", "Refused by your risk limits", failed.filter((x) => x.level === "deny").map((x) => sentence(x.detail)).join(" ")));
      else if (v.action === "confirm" && c.answer === "confirm") steps.append(step("check", "You confirmed it", failed.map((x) => sentence(x.detail)).join(" ")));
      else if (v.action === "confirm") steps.append(step("warn", "Needs your go-ahead", failed.map((x) => sentence(x.detail)).join(" ")));
      else steps.append(step("check", `Inside your risk limits`, `All ${v.checks.length} checks passed`));
    }
    if (c.stage === "filled") steps.append(step("done", `Filled at ${fmt.price(c.fill.price)}`));
    else if (c.confirming) steps.append(step("wait", "Waiting for you", "Say confirm or cancel.", confirmRow()));
    else if (c.stage === "preview") steps.append(step("check", "Preview only", `Say ${long ? "buy" : "short"} ${fmt.base(b.symbol)} to place it.`));
    else if (c.stage === "cancelled") steps.append(step("check", "Cancelled", "Nothing was placed."));
    card.append(steps);
    if (c.error) card.append(el("p", "reply down", c.error));

    const more = el("details", "more");
    more.append(el("summary", "", "Details"));
    const list = el("ul");
    const add = (t, cls) => list.append(el("li", cls || "", t));
    for (const line of b.sizing.log) add(sentence(`Size: ${line}`));
    for (const note of b.notes) add(sentence(note));
    add(b.target === null ? `${fmt.num(b.target_r)}R level at ${fmt.price(b.target_ref)}, for reference. No target is placed.` : `Target ${fmt.price(b.target)} (${fmt.num(b.target_r)}R).`);
    if (b.atr !== null) add(`ATR ${fmt.price(b.atr)}, ${fmt.pct(b.atr_pct)} of price. Volatility is at the ${Math.round(b.vol_rank ?? 0)}th percentile of recent bars.`);
    if (v) { for (const x of v.checks.filter((k) => !k.ok)) add(sentence(x.detail), "is-failed"); add(`Checks passed: ${v.checks.filter((k) => k.ok).map((k) => k.name.replace(/_/g, " ")).join(", ")}.`); }
    more.append(list);
    card.append(more);
    return card;
  }

  function renderEarlier() {
    const list = $("earlier");
    if (!S.earlier.length) { list.replaceChildren(el("li", "earlier-empty", "Nothing yet.")); return; }
    list.replaceChildren(...S.earlier.slice(0, 12).map((item) => {
      const li = el("li", item.nudge ? "is-nudge" : "");
      li.append(el("b", "", item.nudge ? item.title : sentenceCase(item.title)), el("span", "", item.text));
      return li;
    }));
  }

  // ---------------------------------------------------------------- prices and chart
  function onPrice(symbol, price) {
    if (S.state) for (const p of S.state.positions) if (p.symbol === symbol) p.price = price;
    if (S.chart && S.chart.symbol === symbol) {
      S.chart.price = price;
      const last = S.chart.bars[S.chart.bars.length - 1];
      if (!S.forming) S.forming = { o: last ? last[4] : price, h: price, l: price, c: price };
      S.forming.h = Math.max(S.forming.h, price, S.forming.o);
      S.forming.l = Math.min(S.forming.l, price, S.forming.o);
      S.forming.c = price;
    }
  }

  function onTick(ev) {
    for (const [symbol, price] of Object.entries(ev.prices)) onPrice(symbol, price);
    renderQuote(); renderAccount();
    if (S.state) renderPositions();
    drawChart();
  }

  function renderQuote() {
    const c = S.chart;
    if (!c) return;
    $("q-price").textContent = fmt.price(c.price);
    $("q-note").textContent = `${fmt.base(c.symbol)}, ${c.timeframe} bars`;
    document.title = `${fmt.base(c.symbol)} ${fmt.price(c.price)} | Pitcall`;
  }

  const css = getComputedStyle(document.documentElement);
  const C = (name) => css.getPropertyValue(name).trim();
  const canvas = $("chart");
  const ctx = canvas.getContext("2d");

  function drawChart() {
    const c = S.chart;
    const wrap = canvas.parentElement;
    const w = wrap.clientWidth, h = wrap.clientHeight;
    if (!w || !h) return;
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (!c || !c.bars.length) return;

    const font = C("--font");
    const axis = 74, top = 8, bottom = 8;
    const step = w > 900 ? 8 : 6;
    const room = Math.floor((w - axis - 8) / step);
    const bars = c.bars.slice(-Math.max(10, room - 1)).map((b) => ({ o: b[1], h: b[2], l: b[3], c: b[4] }));
    if (S.forming) bars.push({ ...S.forming, forming: true });

    // Levels: the open position's, or the plan on the card for this coin.
    const levels = [];
    if (c.entry !== null) levels.push({ v: c.entry, label: "Entry", color: C("--text-2"), dash: [3, 3] });
    if (c.stop !== null) levels.push({ v: c.stop, label: "Stop", color: C("--down"), dash: [] });
    if (c.target !== null) levels.push({ v: c.target, label: "Target", color: C("--up"), dash: [] });
    const b = S.card && S.card.brief;
    if (b && b.symbol === c.symbol && c.entry === null && S.card.stage !== "refused" && S.card.stage !== "cancelled") {
      levels.push({ v: b.stop, label: "Planned stop", color: C("--down"), dash: [5, 4] });
      levels.push({ v: b.target === null ? b.target_ref : b.target, label: b.target === null ? `${fmt.num(b.target_r)}R level` : "Planned target", color: C("--up"), dash: [5, 4] });
    }

    let lo = Math.min(...bars.map((x) => x.l)), hi = Math.max(...bars.map((x) => x.h));
    const span0 = hi - lo || hi * 0.01;
    for (const lv of levels) if (lv.v > lo - span0 * 1.5 && lv.v < hi + span0 * 1.5) { lo = Math.min(lo, lv.v); hi = Math.max(hi, lv.v); }
    const pad = (hi - lo) * 0.08 || hi * 0.005;
    lo -= pad; hi += pad;
    const y = (v) => top + (hi - v) / (hi - lo) * (h - top - bottom);
    const x0 = w - axis - bars.length * step;

    // Grid and price labels.
    ctx.font = `400 12px ${font}`;
    ctx.textBaseline = "middle";
    ctx.lineWidth = 1;
    const rough = (hi - lo) / 5;
    const mag = Math.pow(10, Math.floor(Math.log10(rough)));
    const nice = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((m) => m >= rough) || rough;
    for (let v = Math.ceil(lo / nice) * nice; v < hi; v += nice) {
      ctx.strokeStyle = "#eef0f3";
      ctx.beginPath(); ctx.moveTo(0, Math.round(y(v)) + 0.5); ctx.lineTo(w - axis, Math.round(y(v)) + 0.5); ctx.stroke();
      if (Math.abs(y(v) - y(c.price)) > 16) {  // keep clear of the last-price tag
        ctx.fillStyle = C("--text-3");
        ctx.fillText(fmt.price(v), w - axis + 12, y(v));
      }
    }

    // Candles.
    const body = step - 3;
    for (let i = 0; i < bars.length; i++) {
      const k = bars[i];
      const color = k.c >= k.o ? C("--up") : C("--down");
      const cx = Math.round(x0 + i * step + step / 2);
      ctx.globalAlpha = k.forming ? 0.6 : 1;
      ctx.strokeStyle = color; ctx.fillStyle = color;
      ctx.beginPath(); ctx.moveTo(cx + 0.5, y(k.h)); ctx.lineTo(cx + 0.5, y(k.l)); ctx.stroke();
      const yo = y(Math.max(k.o, k.c)), yc = y(Math.min(k.o, k.c));
      ctx.fillRect(cx - Math.floor(body / 2), yo, body, Math.max(1, yc - yo));
    }
    ctx.globalAlpha = 1;

    // Levels.
    for (const lv of levels) {
      if (lv.v < lo || lv.v > hi) continue;
      const yy = Math.round(y(lv.v)) + 0.5;
      ctx.strokeStyle = lv.color; ctx.setLineDash(lv.dash); ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.moveTo(0, yy); ctx.lineTo(w - axis, yy); ctx.stroke();
      ctx.setLineDash([]);
      const text = `${lv.label} ${fmt.price(lv.v)}`;
      ctx.font = `500 12px ${font}`;
      const tw = ctx.measureText(text).width;
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, yy - 9, tw + 10, 18);
      ctx.fillStyle = lv.color;
      ctx.fillText(text, 2, yy + 0.5);
    }

    // The last price.
    const yp = Math.round(y(c.price)) + 0.5;
    ctx.strokeStyle = C("--text-3"); ctx.lineWidth = 1; ctx.setLineDash([2, 3]);
    ctx.beginPath(); ctx.moveTo(0, yp); ctx.lineTo(w - axis, yp); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = C("--text");
    ctx.beginPath(); ctx.roundRect(w - axis + 6, yp - 10, axis - 8, 20, 6); ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.font = `500 12px ${font}`;
    ctx.fillText(fmt.price(c.price), w - axis + 13, yp + 0.5);
  }

  new ResizeObserver(drawChart).observe(canvas.parentElement);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(drawChart);

  // ---------------------------------------------------------------- hearing you
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  let recognition = null, recorder = null, finalText = "", liveText = "";
  const input = $("type");

  function setLive(text, on) {
    $("ask").classList.toggle("is-live", on);
    $("talk").setAttribute("aria-pressed", String(on));
    $("hint").textContent = on ? "Listening" : "Space";
    liveText = text;
    if (on || text === "") input.value = text;
  }

  function voiceNote(text) {
    const note = $("voice-note");
    if (text) { note.textContent = text; return; }
    if (S.sttName) note.textContent = `Hold Space to talk. Your voice goes to ${S.sttName}.`;
    else if (SR) note.textContent = "Hold Space to talk, or type and press Return.";
    else note.textContent = "This browser has no speech recognition. Type, use Chrome or Edge, or start Pitcall with --stt.";
  }

  function startTalk() {
    if (S.talking) return;
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    if (S.sttName) return startRecording();
    if (SR) return startRecognition();
    voiceNote();
  }

  function stopTalk() {
    if (!S.talking) return;
    S.talking = false;
    if (recognition) { try { recognition.stop(); } catch (e) { /* already stopped */ } }
    if (recorder && recorder.state === "recording") recorder.stop();
  }

  function startRecognition() {
    S.talking = true;
    finalText = "";
    setLive("", true);
    recognition = new SR();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = navigator.language || "en-US";
    recognition.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        if (e.results[i].isFinal) finalText += e.results[i][0].transcript + " ";
        else interim += e.results[i][0].transcript;
      }
      setLive((finalText + interim).trim(), true);
    };
    recognition.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") voiceNote("The microphone is blocked for this page. Allow it in the address bar, or type.");
      else if (e.error === "no-speech") voiceNote("I did not hear anything. Hold Space while you talk.");
      else if (e.error !== "aborted") voiceNote(`Speech recognition stopped (${e.error}). You can type.`);
    };
    recognition.onend = () => {
      const text = (liveText || finalText).trim();
      recognition = null;
      S.talking = false;
      setLive("", false);
      if (text) send(text, "voice");
    };
    try { recognition.start(); } catch (e) { voiceNote("Speech recognition could not start. You can type."); S.talking = false; setLive("", false); }
  }

  async function startRecording() {
    S.talking = true;
    setLive("", true);
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (e) {
      S.talking = false;
      setLive("", false);
      voiceNote("The microphone is blocked for this page. Allow it in the address bar, or type.");
      return;
    }
    const chunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    recorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      $("hint").textContent = "Transcribing";
      try {
        const wav = await toWav(new Blob(chunks, { type: recorder.mimeType }));
        const resp = await fetch("/api/stt", { method: "POST", headers: { "x-pitcall-token": token, "content-type": "audio/wav" }, body: wav });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        if (data.text) send(data.text, "voice");
        else voiceNote("I did not hear any words in that.");
      } catch (e) {
        voiceNote(String(e.message || e));
      }
      setLive("", false);
      recorder = null;
    };
    recorder.start();
    if (!S.talking) recorder.stop();  // released before the microphone opened
  }

  // The clip as 16 kHz mono 16-bit WAV, which every Whisper server accepts.
  async function toWav(blob) {
    const AC = window.AudioContext || window.webkitAudioContext;
    const ac = new AC();
    const decoded = await ac.decodeAudioData(await blob.arrayBuffer());
    ac.close();
    const rate = 16000;
    const frames = Math.max(1, Math.ceil(decoded.duration * rate));
    const off = new OfflineAudioContext(1, frames, rate);
    const src = off.createBufferSource();
    src.buffer = decoded;
    src.connect(off.destination);
    src.start();
    const data = (await off.startRendering()).getChannelData(0);
    const buf = new ArrayBuffer(44 + data.length * 2);
    const v = new DataView(buf);
    const str = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
    str(0, "RIFF"); v.setUint32(4, 36 + data.length * 2, true); str(8, "WAVE"); str(12, "fmt ");
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
    v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data");
    v.setUint32(40, data.length * 2, true);
    for (let i = 0; i < data.length; i++) {
      const s = Math.max(-1, Math.min(1, data[i]));
      v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([buf], { type: "audio/wav" });
  }

  // ---------------------------------------------------------------- talking back
  function speak(text) {
    if (!$("speak").checked || !window.speechSynthesis || S.talking) return;
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 1.08;
    window.speechSynthesis.speak(u);
  }
  $("speak").addEventListener("change", () => { if (!$("speak").checked && window.speechSynthesis) window.speechSynthesis.cancel(); });

  // ---------------------------------------------------------------- controls
  const typing = (t) => t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable);
  let lastEsc = 0;
  document.addEventListener("keydown", (e) => {
    if (e.code === "Space" && !e.repeat && !typing(e.target) && e.target.tagName !== "BUTTON") { e.preventDefault(); startTalk(); }
    if (e.key === "Escape") {
      const now = Date.now();
      if (now - lastEsc < 1000) { send("halt", "button"); lastEsc = 0; }
      else { lastEsc = now; if (window.speechSynthesis) window.speechSynthesis.cancel(); }
    }
  });
  document.addEventListener("keyup", (e) => { if (e.code === "Space" && !typing(e.target)) stopTalk(); });
  const talk = $("talk");
  talk.addEventListener("pointerdown", (e) => { e.preventDefault(); startTalk(); });
  for (const name of ["pointerup", "pointerleave", "pointercancel"]) talk.addEventListener(name, stopTalk);
  talk.addEventListener("keydown", (e) => { if ((e.code === "Space" || e.code === "Enter") && !e.repeat) { e.preventDefault(); startTalk(); } });
  talk.addEventListener("keyup", (e) => { if (e.code === "Space" || e.code === "Enter") stopTalk(); });

  $("ask").addEventListener("submit", (e) => {
    e.preventDefault();
    send(input.value, "text");
    input.value = "";
  });
  $("kill").addEventListener("click", () => send("halt", "button"));

  // ---------------------------------------------------------------- the demo
  // A short scripted session on the paper account: it writes what a trader
  // would say, word by word, then sends it like speech.
  const DEMO = [
    ["buy bitcoin, half a percent risk", 8000],
    ["confirm", 7000],
    ["what do you think about solana", 8000],
    ["how am I doing", 6000],
    ["close everything", 5000],
  ];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function sayAloud(text, source) {
    const words = text.split(" ");
    for (let i = 1; i <= words.length; i++) {
      setLive(words.slice(0, i).join(" "), true);
      await sleep(170);
    }
    await sleep(300);
    setLive("", false);
    send(text, source || "button");
  }

  async function playDemo() {
    const b = $("demo");
    if (S.demo) { S.demo = false; return; }
    S.demo = true;
    b.textContent = "Stop the demo";
    for (const [text, wait] of DEMO) {
      if (!S.demo) break;
      await sayAloud(text);
      await sleep(wait);
    }
    S.demo = false;
    b.textContent = "Play the demo";
  }
  $("demo").addEventListener("click", playDemo);

  // For scripts and screen recordings: write a line as if it were spoken.
  window.pitcall = { say: sayAloud, send };

  renderNow();
  renderEarlier();
  voiceNote();
  connect();
})();
