/* TripDesk CRM dashboard */
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v) => (v == null ? "—" : "$" + Number(v).toLocaleString("en-US", { maximumFractionDigits: 0 }));
  const num = (v) => (v == null ? "—" : Number(v).toLocaleString("en-US"));
  const dt = (s) => (s ? new Date(s).toLocaleString("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "—");
  const d = (s) => (s ? new Date(s.length === 10 ? s + "T00:00:00" : s).toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" }) : "—");
  const ago = (s) => {
    if (!s) return "—";
    const m = (Date.now() - new Date(s)) / 60000;
    if (m < 1) return "just now";
    if (m < 60) return `${Math.round(m)} min ago`;
    if (m < 1440) return `${Math.round(m / 60)} h ago`;
    return `${Math.round(m / 1440)} d ago`;
  };
  const until = (s) => {
    const m = (new Date(s) - Date.now()) / 60000;
    if (m <= 0) return "due now";
    if (m < 60) return `in ${Math.round(m)} min`;
    if (m < 1440) return `in ${Math.round(m / 60)} h`;
    return `in ${Math.round(m / 1440)} d`;
  };

  async function api(path, opts = {}) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" }, credentials: "same-origin", ...opts });
    if (res.status === 401) { location.href = "/login"; throw new Error("signed out"); }
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = typeof body.detail === "string" ? body.detail : Array.isArray(body.detail) ? body.detail.map((x) => x.msg).join("; ") : `Error ${res.status}`;
      throw new Error(msg);
    }
    return body;
  }
  const post = (p, b) => api(p, { method: "POST", body: JSON.stringify(b || {}) });

  function toast(msg, err) {
    const t = document.createElement("div");
    t.className = "toast" + (err ? " err" : "");
    t.textContent = msg;
    $("#toasts").appendChild(t);
    setTimeout(() => t.remove(), err ? 7000 : 4500);
  }

  const S = { meta: null, me: null, route: "dashboard", timer: null, leadId: null };
  const STAGE = {};
  const tempChip = (t) => `<span class="chip ${t}">${t === "hot" ? "🔥 " : ""}${esc(t)}</span>`;
  const stageChip = (s) => `<span class="stage ${s}">${esc(STAGE[s] || s)}</span>`;

  // ------------------------------------------------------------------ charts (hand-built SVG)
  function barChart(el, rows, series, { height = 200 } = {}) {
    const W = 640, H = height, pad = { l: 34, r: 8, t: 10, b: 26 };
    const max = Math.max(1, ...rows.flatMap((r) => series.map((s) => r[s.key])));
    const nice = Math.ceil(max / 5) * 5 || 5;
    const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
    const gw = iw / rows.length, bw = Math.min(14, (gw - 6) / series.length - 2);
    const y = (v) => pad.t + ih - (v / nice) * ih;
    let g = "";
    for (let i = 0; i <= 4; i++) {
      const v = (nice / 4) * i, yy = y(v);
      g += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${yy}" y2="${yy}" stroke="#eef1f6"/><text x="${pad.l - 6}" y="${yy + 4}" text-anchor="end" font-size="10" fill="#8592a6">${Math.round(v)}</text>`;
    }
    rows.forEach((r, i) => {
      const x0 = pad.l + i * gw + (gw - series.length * (bw + 2)) / 2;
      series.forEach((s, j) => {
        const v = r[s.key], h = Math.max(0, ih - (y(v) - pad.t));
        const x = x0 + j * (bw + 2);
        if (v > 0) g += `<path d="M${x},${pad.t + ih} v${-h + 3} q0,-3 3,-3 h${bw - 6} q3,0 3,3 v${h - 3} z" fill="${s.color}"/>`;
      });
      if (i % 2 === 0 || rows.length <= 8) {
        const label = new Date(r.day + "T00:00:00").toLocaleDateString("en-GB", { day: "2-digit", month: "short" });
        g += `<text x="${pad.l + i * gw + gw / 2}" y="${H - 8}" text-anchor="middle" font-size="10" fill="#8592a6">${label}</text>`;
      }
      g += `<rect class="hit" data-i="${i}" x="${pad.l + i * gw}" y="${pad.t}" width="${gw}" height="${ih}" fill="transparent"/>`;
    });
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily leads and bookings">${g}</svg><div class="tip"></div>`;
    const tip = $(".tip", el), svg = $("svg", el);
    $$(".hit", el).forEach((h) => {
      h.addEventListener("mouseenter", () => {
        const r = rows[+h.dataset.i];
        const box = svg.getBoundingClientRect(), hb = h.getBoundingClientRect();
        tip.innerHTML = `<b>${new Date(r.day + "T00:00:00").toLocaleDateString("en-GB", { weekday: "short", day: "2-digit", month: "short" })}</b><br>` +
          series.map((s) => `${s.label}: ${r[s.key]}`).join(" · ");
        tip.style.left = `${hb.left - box.left + hb.width / 2}px`;
        tip.style.top = `${hb.top - box.top + 20}px`;
        tip.style.opacity = 1;
        h.setAttribute("fill", "#0f3d5e0a");
      });
      h.addEventListener("mouseleave", () => { tip.style.opacity = 0; h.setAttribute("fill", "transparent"); });
    });
  }

  function ring(pct, color) {
    const r = 16, c = 2 * Math.PI * r, off = c * (1 - Math.max(0, Math.min(100, pct)) / 100);
    return `<svg class="ring" viewBox="0 0 40 40"><circle cx="20" cy="20" r="${r}" fill="none" stroke="#eef1f6" stroke-width="4"/><circle cx="20" cy="20" r="${r}" fill="none" stroke="${color}" stroke-width="4" stroke-linecap="round" stroke-dasharray="${c}" stroke-dashoffset="${off}" transform="rotate(-90 20 20)"/><text x="20" y="24" text-anchor="middle" font-size="11" font-weight="700" fill="#152033">${pct}</text></svg>`;
  }

  // ------------------------------------------------------------------ views
  const VIEWS = {};

  VIEWS.dashboard = async (el) => {
    const data = await api("/api/dashboard?days=7");
    const k = data.kpis, a = data.automation;
    const delta = k.leads_prev ? Math.round(((k.leads_period - k.leads_prev) / k.leads_prev) * 100) : null;
    el.innerHTML = `
      ${a.whatsapp_mode === "demo" || a.gmail_mode === "demo" ? `<div class="demo-banner">ℹ️ <span><b>Demo mode:</b> WhatsApp and Gmail messages are generated by n8n and logged in <a href="#/inbox">Messages</a> instead of being delivered. Connect the credentials in n8n to go live — no code change.</span></div>` : ""}
      <div class="grid g-kpi">
        <div class="card kpi"><div class="lbl">New leads · 7 days</div><div class="val">${num(k.leads_period)}</div><div class="sub">${delta == null ? "" : `<span class="delta ${delta >= 0 ? "up" : "down"}">${delta >= 0 ? "▲" : "▼"} ${Math.abs(delta)}%</span> vs previous 7 days`}</div></div>
        <div class="card kpi${k.within_sla_pct != null && k.within_sla_pct < 70 ? "" : ""}"><div class="lbl">Speed to lead (median)</div><div class="val">${k.speed_to_lead_median_min ?? "—"}<span style="font-size:15px;color:#8592a6"> min</span></div><div class="sub">${k.within_sla_pct ?? "—"}% called within ${S.meta.sla_minutes} min</div></div>
        <div class="card kpi"><div class="lbl">Revenue this month</div><div class="val">${money(k.revenue_month)}</div><div class="sub">${money(k.collected_month)} collected · ${k.bookings_period} bookings in 7 days</div></div>
        <div class="card kpi"><div class="lbl">Open pipeline</div><div class="val">${money(k.pipeline_value)}</div><div class="sub">${k.open_leads} open leads · ${k.conversion_30d ?? "—"}% conversion (30 d)</div></div>
        <div class="card kpi ${k.sla_breaches ? "alert" : ""}"><div class="lbl">Waiting past SLA</div><div class="val">${k.sla_breaches}</div><div class="sub">new leads not called in ${S.meta.sla_minutes} min</div></div>
        <div class="card kpi ${k.overdue_tasks ? "alert" : ""}"><div class="lbl">Overdue tasks</div><div class="val">${k.overdue_tasks}</div><div class="sub"><a href="#/tasks">Open task list →</a></div></div>
        <div class="card kpi"><div class="lbl">Net Promoter Score</div><div class="val">${k.nps ?? "—"}</div><div class="sub">${k.nps_responses} responses after trips</div></div>
        <div class="card kpi ${a.open_errors ? "alert" : ""}"><div class="lbl">Automation health</div><div class="val">${a.success_pct}<span style="font-size:15px;color:#8592a6">%</span></div><div class="sub">${a.runs_24h} runs in 24 h · ${a.open_errors} open errors</div></div>
      </div>
      <div class="grid g-2" style="margin-top:14px">
        <div class="card"><div class="card-h"><h2>Leads and bookings · last 14 days</h2><div class="grow"></div><div class="legend"><span><i style="background:var(--series-1)"></i>Leads</span><span><i style="background:var(--series-2)"></i>Bookings</span></div></div><div class="card-b"><div class="chart" id="trend"></div></div></div>
        <div class="card"><div class="card-h"><h2>Pipeline</h2><div class="grow"></div><a href="#/pipeline" class="muted" style="font-size:12.5px">Open board →</a></div><div class="card-b"><div class="funnel" id="funnel"></div></div></div>
      </div>
      <div class="grid g-3" style="margin-top:14px">
        <div class="card"><div class="card-h"><h2>Lead sources · 30 days</h2></div><div class="card-b"><div class="funnel" id="sources"></div></div></div>
        <div class="card" style="grid-column:span 1"><div class="card-h"><h2>Agent leaderboard · 30 days</h2></div><div class="card-b" style="padding:0"><table class="table"><thead><tr><th>Agent</th><th class="r">Leads</th><th class="r">Speed</th><th class="r">Bookings</th><th class="r">Revenue</th></tr></thead><tbody>
          ${data.agents.map((g) => `<tr><td>${esc(g.name)}</td><td class="r num">${g.leads}</td><td class="r num">${g.speed_med == null ? "—" : g.speed_med + "m"}</td><td class="r num">${g.bookings}</td><td class="r num">${money(g.revenue)}</td></tr>`).join("")}
        </tbody></table></div></div>
        <div class="card"><div class="card-h"><h2>Automation</h2><div class="grow"></div><span class="chip ${a.online ? "good" : "warn"}">${a.online ? "● n8n online" : "○ n8n idle"}</span></div><div class="card-b"><div class="health">
          <div class="hcell"><small>Messages sent · 24 h</small><b>${a.messages_24h}</b></div>
          <div class="hcell"><small>Replies received · 24 h</small><b>${a.inbound_24h}</b></div>
          <div class="hcell"><small>WhatsApp</small><b style="font-size:14px">${a.whatsapp_mode === "live" ? "🟢 Live" : "🟡 Demo mode"}</b></div>
          <div class="hcell"><small>Gmail</small><b style="font-size:14px">${a.gmail_mode === "live" ? "🟢 Live" : "🟡 Demo mode"}</b></div>
        </div><div style="margin-top:12px"><a class="btn sm" href="#/automations">Workflows &amp; error queue →</a></div></div></div>
      </div>`;
    barChart($("#trend"), data.trend, [{ key: "leads", label: "Leads", color: "#257de0" }, { key: "bookings", label: "Bookings", color: "#f47230" }]);
    const fmax = Math.max(1, ...data.funnel.map((f) => f.count));
    $("#funnel").innerHTML = data.funnel.map((f) => `<a class="frow ${f.stage === "lost" ? "lost" : ""}" href="#/leads?stage=${f.stage}" style="color:inherit;text-decoration:none" title="${esc(STAGE[f.stage])}: ${f.count}"><span>${esc(STAGE[f.stage])}</span><span class="bar"><i style="width:${(f.count / fmax) * 100}%"></i></span><span class="n">${f.count}</span></a>`).join("");
    const smax = Math.max(1, ...data.sources.map((s) => s.leads));
    $("#sources").innerHTML = data.sources.map((s) => `<div class="frow" title="${s.won} won of ${s.leads}"><span>${esc(s.source.replace("_", " "))}</span><span class="bar"><i style="width:${(s.leads / smax) * 100}%"></i></span><span class="n">${s.leads}</span></div>`).join("") || `<div class="empty">No leads yet</div>`;
  };

  VIEWS.pipeline = async (el) => {
    const leads = await api("/api/leads?limit=500");
    const cols = ["new", "contacted", "qualified", "quote_sent", "negotiation", "booked"];
    el.innerHTML = `<div class="toolbar"><span class="muted">Drag a card to move it. Moving to <b>Quote sent</b> or <b>Booked</b> opens the quote / booking form, which triggers the n8n workflows.</span></div>
      <div class="board">${cols.map((c) => {
        const items = leads.filter((l) => l.stage === c);
        const val = items.reduce((s, l) => s + (l.quote_amount || 0), 0);
        return `<div class="col" data-stage="${c}"><div class="col-h"><span>${esc(STAGE[c])} <small>${items.length}</small></span><small>${val ? money(val) : ""}</small></div><div class="col-list">${items.slice(0, 60).map(kcard).join("")}</div></div>`;
      }).join("")}</div>`;
    let dragId = null;
    $$(".kcard", el).forEach((k) => {
      k.addEventListener("dragstart", (e) => { dragId = +k.dataset.id; e.dataTransfer.effectAllowed = "move"; });
      k.addEventListener("click", () => openLead(+k.dataset.id));
    });
    $$(".col", el).forEach((col) => {
      col.addEventListener("dragover", (e) => { e.preventDefault(); col.classList.add("drop"); });
      col.addEventListener("dragleave", () => col.classList.remove("drop"));
      col.addEventListener("drop", async (e) => {
        e.preventDefault(); col.classList.remove("drop");
        const stage = col.dataset.stage;
        if (!dragId) return;
        if (stage === "quote_sent") return quoteModal(dragId);
        if (stage === "booked") return bookModal(dragId);
        try { await api(`/api/leads/${dragId}`, { method: "PATCH", body: JSON.stringify({ stage }) }); toast(`Moved to ${STAGE[stage]}`); render(); }
        catch (err) { toast(err.message, true); }
      });
    });
  };
  const kcard = (l) => `<div class="kcard" draggable="true" data-id="${l.id}"><b>${esc(l.name)}</b><div class="t">${esc(l.destination || l.trip_type || "Trip")} · ${l.pax} pax</div><div class="m"><span>${tempChip(l.temperature)}</span><span class="num">${l.quote_amount ? money(l.quote_amount) : money(l.budget)}</span></div><div class="m"><span>${esc(l.agent_name || "Unassigned")}</span><span>${ago(l.created_at)}</span></div></div>`;

  VIEWS.leads = async (el, params) => {
    const stage = params.get("stage") || "";
    const q = params.get("q") || "";
    const temp = params.get("temperature") || "";
    const qs = new URLSearchParams({ limit: "300" });
    if (stage) qs.set("stage", stage);
    if (q) qs.set("q", q);
    if (temp) qs.set("temperature", temp);
    const leads = await api(`/api/leads?${qs}`);
    el.innerHTML = `<div class="toolbar">
        <select class="input" id="fStage"><option value="">All stages</option><option value="open">All open</option>${S.meta.stages.map((s) => `<option value="${s.key}" ${s.key === stage ? "selected" : ""}>${esc(s.label)}</option>`).join("")}</select>
        <div class="seg" id="fTemp">${["", "hot", "warm", "cold"].map((t) => `<button data-t="${t}" aria-pressed="${t === temp}">${t || "All"}</button>`).join("")}</div>
        <span class="muted">${leads.length} leads${q ? ` matching “${esc(q)}”` : ""}</span><div class="grow"></div>
        <button class="btn primary" id="btnNew">+ New lead</button></div>
      <div class="card"><div class="table-wrap"><table class="table"><thead><tr><th>Lead</th><th>Trip</th><th>Stage</th><th>Score</th><th>Agent</th><th>Source</th><th class="r">Value</th><th>Created</th><th>First call</th></tr></thead><tbody>
      ${leads.map((l) => {
        const speed = l.first_contact_at ? Math.round((new Date(l.first_contact_at) - new Date(l.created_at)) / 60000) : null;
        return `<tr class="click" data-id="${l.id}"><td><b>${esc(l.name)}</b><div class="dim mono" style="font-size:11.5px">${esc(l.ref)}${l.opted_out ? " · opted out" : ""}</div></td>
        <td>${esc(l.destination || "—")}<div class="dim" style="font-size:11.5px">${esc(l.trip_type || "")} · ${l.pax} pax · ${d(l.travel_date)}</div></td>
        <td>${stageChip(l.stage)}</td><td>${tempChip(l.temperature)} <span class="num dim">${l.score}</span></td><td>${esc(l.agent_name || "—")}</td><td class="muted">${esc(l.source.replace("_", " "))}</td>
        <td class="r num">${l.quote_amount ? money(l.quote_amount) : `<span class="dim">${money(l.budget)}</span>`}</td><td class="muted">${ago(l.created_at)}</td>
        <td>${speed == null ? (l.stage === "new" ? `<span class="chip ${(Date.now() - new Date(l.created_at)) / 60000 > S.meta.sla_minutes ? "bad" : "warn"}">waiting ${ago(l.created_at).replace(" ago", "")}</span>` : "—") : `<span class="chip ${speed <= S.meta.sla_minutes ? "good" : "warn"}">${speed} min</span>`}</td></tr>`;
      }).join("") || `<tr><td colspan="9" class="empty">No leads match</td></tr>`}
      </tbody></table></div></div>`;
    $("#fStage").addEventListener("change", (e) => go("leads", { stage: e.target.value, q, temperature: temp }));
    $("#fTemp").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) go("leads", { stage, q, temperature: b.dataset.t }); });
    $$("tr.click", el).forEach((tr) => tr.addEventListener("click", () => openLead(+tr.dataset.id)));
    $("#btnNew").addEventListener("click", newLeadModal);
  };

  VIEWS.bookings = async (el) => {
    const rows = await api("/api/bookings");
    el.innerHTML = `<div class="card"><div class="table-wrap"><table class="table"><thead><tr><th>Booking</th><th>Customer</th><th>Package</th><th>Travel</th><th>Status</th><th class="r">Total</th><th class="r">Balance</th><th>Balance due</th><th>NPS</th></tr></thead><tbody>
      ${rows.map((b) => `<tr class="click" data-lead="${b.lead_id}"><td class="mono">${esc(b.ref)}</td><td>${esc(b.name)}<div class="dim" style="font-size:11.5px">${esc(b.agent_name || "")}</div></td><td>${esc(b.package)}</td>
      <td>${d(b.travel_start)} – ${d(b.travel_end)}</td><td><span class="chip ${b.status === "travelling" ? "info" : b.status === "completed" ? "" : "good"}">${esc(b.status)}</span></td>
      <td class="r num">${money(b.amount)}</td><td class="r num">${b.balance > 0 ? `<b>${money(b.balance)}</b>` : `<span class="chip good">paid</span>`}</td>
      <td>${b.balance > 0 ? `<span class="${new Date(b.balance_due_date) < new Date() ? "chip bad" : ""}">${d(b.balance_due_date)}</span>` : "—"}</td>
      <td>${b.nps == null ? "—" : `<span class="chip ${b.nps >= 9 ? "good" : b.nps >= 7 ? "" : "bad"}">${b.nps}</span>`}</td></tr>`).join("") || `<tr><td colspan="9" class="empty">No bookings yet</td></tr>`}
    </tbody></table></div></div>`;
    $$("tr.click", el).forEach((tr) => tr.addEventListener("click", () => openLead(+tr.dataset.lead)));
  };

  VIEWS.inbox = async (el, params) => {
    const dir = params.get("dir") || "";
    const ch = params.get("ch") || "";
    const qs = new URLSearchParams({ limit: "200" });
    if (dir) qs.set("direction", dir);
    if (ch) qs.set("channel", ch);
    const rows = await api(`/api/messages?${qs}`);
    el.innerHTML = `<div class="toolbar"><div class="seg" id="fDir">${[["", "All"], ["out", "Sent"], ["in", "Received"]].map(([v, l]) => `<button data-v="${v}" aria-pressed="${v === dir}">${l}</button>`).join("")}</div>
      <div class="seg" id="fCh">${[["", "All channels"], ["whatsapp", "WhatsApp"], ["email", "Email"]].map(([v, l]) => `<button data-v="${v}" aria-pressed="${v === ch}">${l}</button>`).join("")}</div>
      <span class="muted">Every message the automations sent or received, with its delivery status.</span></div>
      <div class="card"><div class="table-wrap"><table class="table"><thead><tr><th>When</th><th></th><th>Lead</th><th>Template</th><th>To / from</th><th>Message</th><th>Status</th></tr></thead><tbody>
      ${rows.map((m) => `<tr class="${m.lead_id ? "click" : ""}" data-lead="${m.lead_id || ""}"><td class="muted" style="white-space:nowrap">${dt(m.ts)}</td>
        <td>${m.channel === "whatsapp" ? "💬" : "✉️"} ${m.direction === "in" ? "⬅" : "➡"}</td><td>${esc(m.lead_name || "—")}<div class="dim mono" style="font-size:11.5px">${esc(m.lead_ref || "")}</div></td>
        <td class="mono" style="font-size:12px">${esc(m.template || (m.direction === "in" ? "reply" : ""))}</td><td class="mono" style="font-size:12px">${esc(m.to_addr || "")}</td>
        <td style="max-width:420px">${m.subject ? `<b>${esc(m.subject)}</b><br>` : ""}<span class="muted">${esc((m.body || "").slice(0, 160))}${(m.body || "").length > 160 ? "…" : ""}</span></td>
        <td>${msgStatus(m)}</td></tr>`).join("") || `<tr><td colspan="7" class="empty">No messages yet</td></tr>`}
      </tbody></table></div></div>`;
    $("#fDir").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) go("inbox", { dir: b.dataset.v, ch }); });
    $("#fCh").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) go("inbox", { dir, ch: b.dataset.v }); });
    $$("tr.click", el).forEach((tr) => tr.addEventListener("click", () => openLead(+tr.dataset.lead)));
  };
  const msgStatus = (m) => {
    const map = { sent: "good", simulated: "info", received: "good", failed: "bad", skipped: "" };
    const label = m.status === "simulated" ? "demo · logged" : m.status;
    return `<span class="chip ${map[m.status] || ""}" title="${esc(m.error || "")}">${esc(label)}</span>${m.error && m.status !== "simulated" ? `<div class="dim" style="font-size:11px;max-width:200px">${esc(m.error)}</div>` : ""}`;
  };

  VIEWS.tasks = async (el) => {
    const rows = await api("/api/tasks?status=open");
    el.innerHTML = `<div class="toolbar"><span class="muted">Tasks are opened by the workflows (call new lead, reply to customer, chase balance, service recovery) and by agents.</span></div>
      <div class="card"><div class="table-wrap"><table class="table"><thead><tr><th>Task</th><th>Lead</th><th>Owner</th><th>Priority</th><th>Due</th><th>Source</th><th></th></tr></thead><tbody>
      ${rows.map((t) => {
        const overdue = new Date(t.due_at) < new Date();
        return `<tr><td><b>${esc(t.title)}</b></td><td>${t.lead_id ? `<a href="#" data-lead="${t.lead_id}">${esc(t.lead_name)}</a> <span class="dim mono">${esc(t.lead_ref)}</span>` : "—"}</td>
        <td>${esc(t.agent_name || "—")}</td><td><span class="chip ${t.priority === "high" ? "bad" : ""}">${esc(t.priority)}</span></td>
        <td><span class="chip ${overdue ? "bad" : "info"}">${overdue ? "overdue " + ago(t.due_at).replace(" ago", "") : until(t.due_at)}</span></td><td class="muted">${esc(t.created_by)}</td>
        <td class="r"><button class="btn sm" data-done="${t.id}">✓ Done</button></td></tr>`;
      }).join("") || `<tr><td colspan="7" class="empty">No open tasks 🎉</td></tr>`}
      </tbody></table></div></div>`;
    $$("[data-lead]", el).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); openLead(+a.dataset.lead); }));
    $$("[data-done]", el).forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try { await post(`/api/tasks/${b.dataset.done}/done`); toast("Task completed"); render(); } catch (err) { toast(err.message, true); b.disabled = false; }
    }));
  };

  VIEWS.automations = async (el) => {
    const [data, errors] = await Promise.all([api("/api/automations"), api("/api/errors")]);
    const phases = [...new Set(data.workflows.map((w) => w.phase))];
    const hb = data.heartbeat;
    const openErr = errors.filter((e) => e.status !== "resolved");
    el.innerHTML = `
      <div class="grid g-kpi" style="margin-bottom:14px">
        <div class="card kpi"><div class="lbl">Automation engine (n8n)</div><div class="val" style="font-size:18px">${hb ? `<span class="chip good">● heartbeat ${ago(hb.at)}</span>` : `<span class="chip warn">no heartbeat yet</span>`}</div><div class="sub"><a href="/n8n" target="_blank" rel="noopener">Open the n8n editor ↗</a></div></div>
        <div class="card kpi"><div class="lbl">CRM → n8n events · 24 h</div><div class="val">${data.events.delivered_24h}</div><div class="sub">${data.events.pending} pending · ${data.events.failed} retrying · ${data.events.dead} dead-lettered</div></div>
        <div class="card kpi"><div class="lbl">Channels</div><div class="val" style="font-size:15px">💬 WhatsApp: ${data.channels.whatsapp === "live" ? "live" : "demo"}<br>✉️ Gmail: ${data.channels.gmail === "live" ? "live" : "demo"}</div><div class="sub">Demo mode logs every message to the outbox</div></div>
        <div class="card kpi ${openErr.length ? "alert" : ""}"><div class="lbl">Error queue</div><div class="val">${openErr.length}</div><div class="sub">open · auto-retried with backoff, 3 attempts</div></div>
      </div>
      <div class="card" style="margin-bottom:14px"><div class="card-h"><h2>How it fits together</h2></div><div class="card-b"><div class="flow"><span>Website / CRM</span><i>→ event outbox →</i><span>n8n workflow</span><i>→</i><span>CRM automation API</span><i>→</i><span>90 · Send message</span><i>→</i><span>WhatsApp Cloud API · Gmail · Outbox</span><i>⟲ failures →</i><span>99 · Error handler</span><i>→</i><span>98 · Retry</span></div></div></div>
      <div class="grid g-2">
        <div class="card"><div class="card-h"><h2>Workflows</h2><div class="grow"></div><span class="dim" style="font-size:12px">runs = last 7 days</span></div>
          ${phases.map((p) => `<div class="phase">${esc(p)}</div>` + data.workflows.filter((w) => w.phase === p).map((w) => `
            <div class="wf"><div><h3>${esc(w.name)}</h3><p>${esc(w.summary)}</p><div class="meta"><span class="chip">${esc(w.trigger)}</span>${w.runs_7d ? `<span class="chip ${w.ok_7d === w.runs_7d ? "good" : "warn"}">${w.ok_7d}/${w.runs_7d} ok</span>` : ""}${w.items_7d ? `<span class="chip info">${w.items_7d} items</span>` : ""}</div></div>
            <div class="side-r">${w.key === "heartbeat" && hb ? `last beat ${ago(hb.at)}` : w.last_run ? `last run ${ago(w.last_run)}` : `<span class="dim">${w.key === "send-message" ? "runs inside other workflows" : w.key === "error-handler" ? "runs only on failures" : "waiting for first trigger"}</span>`}${w.runnable ? `<button class="btn sm" data-run="${w.key}">▶ Run now</button>` : ""}</div></div>`).join("")).join("")}
        </div>
        <div style="display:flex;flex-direction:column;gap:14px;min-width:0">
          <div class="card"><div class="card-h"><h2>Error queue</h2><div class="grow"></div><span class="dim" style="font-size:12px">from 99 · Error handler</span></div>
            <div class="card-b" style="padding:0">${errors.length ? errors.slice(0, 30).map((e) => `
              <div class="wf"><div><h3>${esc(e.workflow)} <span class="chip ${e.status === "resolved" ? "good" : e.status === "dead" ? "bad" : "warn"}">${esc(e.status)}</span></h3>
              <p>${esc(e.message)}</p><div class="meta"><span class="dim" style="font-size:12px">${dt(e.ts)}${e.node ? " · node: " + esc(e.node) : ""} · retries ${e.retries}/3</span>${e.execution_url ? `<a href="${esc(e.execution_url)}" target="_blank" rel="noopener" style="font-size:12px">execution ↗</a>` : ""}</div>${e.resolution ? `<p class="dim">${esc(e.resolution)}</p>` : ""}</div>
              <div class="side-r">${e.status !== "resolved" ? `${e.retry_target ? `<button class="btn sm" data-retry="${e.id}">↻ Retry</button>` : ""}<button class="btn sm" data-resolve="${e.id}">Resolve</button>` : ""}</div></div>`).join("") : `<div class="empty">No errors. Failed executions land here automatically.</div>`}</div></div>
          <div class="card"><div class="card-h"><h2>Recent runs</h2></div><div class="card-b" style="padding:0;max-height:420px;overflow:auto"><table class="table"><tbody>
            ${data.recent.map((r) => `<tr><td class="muted" style="white-space:nowrap">${dt(r.ts)}</td><td>${esc(r.workflow)}</td><td><span class="chip ${r.status === "success" ? "good" : "bad"}">${esc(r.status)}</span></td><td class="r num">${r.items}</td><td class="muted" style="font-size:12px">${esc(r.note || "")}</td></tr>`).join("") || `<tr><td class="empty">No runs yet</td></tr>`}
          </tbody></table></div></div>
        </div>
      </div>`;
    $$("[data-run]", el).forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true; b.textContent = "Running…";
      try { const r = await post(`/api/automations/${b.dataset.run}/run`); toast(r.summary || `Workflow finished · ${r.items ?? 0} items`); render(); }
      catch (err) { toast(err.message, true); b.disabled = false; b.textContent = "▶ Run now"; }
    }));
    $$("[data-retry]", el).forEach((b) => b.addEventListener("click", async () => {
      try { await post(`/api/errors/${b.dataset.retry}/retry`); toast("Queued — the Retry workflow picks it up within minutes"); render(); } catch (err) { toast(err.message, true); }
    }));
    $$("[data-resolve]", el).forEach((b) => b.addEventListener("click", async () => {
      try { await post(`/api/errors/${b.dataset.resolve}/resolve`); toast("Marked resolved"); render(); } catch (err) { toast(err.message, true); }
    }));
  };

  // ------------------------------------------------------------------ lead drawer
  const drawer = $("#drawer");
  drawer.addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closeLead(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && drawer.classList.contains("open") && !$("#modalRoot").children.length) closeLead(); });
  function closeLead() { drawer.classList.remove("open"); drawer.setAttribute("aria-hidden", "true"); S.leadId = null; if (location.hash.startsWith("#/leads/")) history.replaceState(null, "", "#/leads"); }

  async function openLead(id, tab = "timeline") {
    S.leadId = id;
    let l;
    try { l = await api(`/api/leads/${id}`); } catch (err) { toast(err.message, true); return; }
    const icon = { created: "📥", assigned: "👤", whatsapp: "💬", whatsapp_in: "💬", email: "✉️", email_in: "✉️", call: "📞", note: "📝", stage: "➜", quote: "💲", booking: "✅", payment: "💳", sla: "⏰", task: "☑️", feedback: "⭐", nps: "⭐", optout: "🚫", winback: "🔁", enquiry: "📥" };
    const speed = l.first_contact_at ? Math.round((new Date(l.first_contact_at) - new Date(l.created_at)) / 60000) : null;
    const booked = ["booked", "travelling", "completed"].includes(l.stage);
    $("#drawerBody").innerHTML = `
      <div class="sheet-h"><div class="score">${ring(l.score, l.temperature === "hot" ? "#dc2626" : l.temperature === "warm" ? "#d97706" : "#2563eb")}</div>
        <div class="grow"><h2 id="leadTitle">${esc(l.name)}</h2><div class="row" style="margin-top:4px;gap:6px"><span class="mono dim">${esc(l.ref)}</span>${stageChip(l.stage)}${tempChip(l.temperature)}${l.opted_out ? `<span class="chip bad">opted out</span>` : ""}</div></div>
        <button class="x" data-close aria-label="Close">×</button></div>
      <div class="sheet-b">
        <div class="row">
          <button class="btn" data-act="call">📞 Log call</button>
          <button class="btn" data-act="note">📝 Note</button>
          ${!booked ? `<button class="btn" data-act="quote">💲 ${l.quote_amount ? "Re-quote" : "Send quote"}</button><button class="btn primary" data-act="book">✅ Book</button>` : ""}
          ${!booked && l.stage !== "lost" ? `<button class="btn danger" data-act="lost">Mark lost</button>` : ""}
          <select class="input" id="reassign" style="margin-left:auto" aria-label="Assigned agent">${S.meta.agents.filter((a) => a.role === "agent").map((a) => `<option value="${a.id}" ${a.id === l.agent_id ? "selected" : ""}>👤 ${esc(a.name)}</option>`).join("")}</select>
        </div>
        <div class="kv">
          <div><small>Phone</small><b class="mono">${esc(l.phone || "—")}</b></div>
          <div><small>Email</small><b>${esc(l.email || "—")}</b></div>
          <div><small>Source</small><b>${esc((l.source || "").replace("_", " "))}</b></div>
          <div><small>Trip</small><b>${esc(l.destination || "—")} · ${esc(l.trip_type || "trip")}</b></div>
          <div><small>Dates</small><b>${d(l.travel_date)}${l.return_date ? " – " + d(l.return_date) : ""}</b></div>
          <div><small>Travellers · budget</small><b>${l.pax} · ${money(l.budget)}</b></div>
          <div><small>Quote</small><b>${l.quote_amount ? `${money(l.quote_amount)}<br><span class="muted" style="font-weight:400">${esc(l.quote_package || "")}</span>` : "—"}</b></div>
          <div><small>Speed to lead</small><b>${speed == null ? "not contacted yet" : speed + " min"}</b></div>
          <div><small>Next follow-up</small><b>${l.next_followup_at ? `step ${l.followup_step + 1} · ${until(l.next_followup_at)}` : "—"}</b></div>
        </div>
        ${l.notes ? `<div class="card card-b"><small class="dim">Customer notes</small><div>${esc(l.notes)}</div></div>` : ""}
        <div class="tabs" role="tablist">${[["timeline", `Timeline (${l.activities.length})`], ["messages", `Messages (${l.messages.length})`], ["tasks", `Tasks (${l.tasks.filter((t) => t.status === "open").length})`], ["booking", `Booking (${l.bookings.length})`]].map(([k, lab]) => `<button role="tab" data-tab="${k}" aria-selected="${k === tab}">${lab}</button>`).join("")}</div>
        <div id="tabBody"></div>
      </div>`;
    const tabs = {
      timeline: () => `<ul class="timeline">${l.activities.map((a) => `<li><span class="ticon ${a.actor === "automation" ? "automation" : a.actor === "customer" ? "customer" : ""}">${icon[a.type] || "•"}</span><div><div class="tx">${esc(a.text)}</div><div class="w">${dt(a.ts)} · ${esc(a.actor)}</div></div></li>`).join("")}</ul>`,
      messages: () => `<div class="msgs">${l.messages.slice().reverse().map((m) => `<div class="bubble ${m.direction}"><div class="h"><span>${m.channel === "whatsapp" ? "💬 WhatsApp" : "✉️ Email"}</span><span>${dt(m.ts)}</span>${m.template ? `<span class="mono">${esc(m.template)}</span>` : ""}${m.direction === "out" ? msgStatus(m) : ""}</div>${m.subject ? `<b>${esc(m.subject)}</b>\n` : ""}${esc(m.body)}</div>`).join("") || `<div class="empty">No messages yet</div>`}</div>`,
      tasks: () => l.tasks.length ? `<table class="table"><tbody>${l.tasks.map((t) => `<tr><td>${t.status === "done" ? "✅" : "⬜"} ${esc(t.title)}</td><td class="muted">${esc(t.agent_name || "")}</td><td>${t.status === "open" ? `<span class="chip ${new Date(t.due_at) < new Date() ? "bad" : "info"}">${new Date(t.due_at) < new Date() ? "overdue" : until(t.due_at)}</span>` : `<span class="dim">${dt(t.done_at)}</span>`}</td><td class="r">${t.status === "open" ? `<button class="btn sm" data-done="${t.id}">Done</button>` : ""}</td></tr>`).join("")}</tbody></table>` : `<div class="empty">No tasks</div>`,
      booking: () => l.bookings.map((b) => `<div class="card card-b"><div class="row"><b class="mono">${esc(b.ref)}</b><span class="chip good">${esc(b.status)}</span><div style="flex:1"></div>${b.balance > 0 ? `<button class="btn sm" data-pay="${b.id}" data-bal="${b.balance}">💳 Record payment</button>` : `<span class="chip good">fully paid</span>`}</div>
        <div class="kv" style="margin-top:10px"><div><small>Package</small><b>${esc(b.package)}</b></div><div><small>Travel</small><b>${d(b.travel_start)} – ${d(b.travel_end)}</b></div><div><small>Total · paid</small><b>${money(b.amount)} · ${money(b.paid)}</b></div>
        <div><small>Balance</small><b>${money(b.balance)}</b></div><div><small>Balance due</small><b>${d(b.balance_due_date)}</b></div><div><small>Customer NPS</small><b>${b.nps ?? "—"}</b></div></div>
        <div class="dim" style="margin-top:8px;font-size:12px">Automation notices: ${Object.keys(b.notices || {}).join(", ") || "none yet"}</div></div>`).join("") || `<div class="empty">Not booked yet</div>`,
    };
    const show = (k) => {
      $$(".tabs button", drawer).forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === k)));
      $("#tabBody").innerHTML = tabs[k]();
      $$("[data-done]", drawer).forEach((b) => b.addEventListener("click", async () => { await post(`/api/tasks/${b.dataset.done}/done`); openLead(id, "tasks"); }));
      $$("[data-pay]", drawer).forEach((b) => b.addEventListener("click", () => payModal(+b.dataset.pay, +b.dataset.bal)));
    };
    $$(".tabs button", drawer).forEach((b) => b.addEventListener("click", () => show(b.dataset.tab)));
    show(tab);
    $$("[data-act]", drawer).forEach((b) => b.addEventListener("click", () => ({ call: () => activityModal(id, "call"), note: () => activityModal(id, "note"), quote: () => quoteModal(id, l), book: () => bookModal(id, l), lost: () => lostModal(id) })[b.dataset.act]()));
    $("#reassign").addEventListener("change", async (e) => {
      try { await api(`/api/leads/${id}`, { method: "PATCH", body: JSON.stringify({ agent_id: +e.target.value }) }); toast("Lead reassigned"); openLead(id); } catch (err) { toast(err.message, true); }
    });
    if (!drawer.classList.contains("open")) { drawer.classList.add("open"); drawer.setAttribute("aria-hidden", "false"); }
  }

  // ------------------------------------------------------------------ modals
  function modal(title, fields, submitLabel, onSubmit) {
    const root = $("#modalRoot");
    root.innerHTML = `<div class="modal"><div class="box" role="dialog" aria-modal="true" aria-label="${esc(title)}"><h3>${esc(title)}</h3><form>${fields}<div class="acts"><button type="button" class="btn" data-cancel>Cancel</button><button class="btn primary" type="submit">${esc(submitLabel)}</button></div></form></div></div>`;
    const close = () => { root.innerHTML = ""; };
    $("[data-cancel]", root).addEventListener("click", close);
    $(".modal", root).addEventListener("click", (e) => { if (e.target.classList.contains("modal")) close(); });
    const form = $("form", root);
    setTimeout(() => form.querySelector("input,textarea,select")?.focus(), 30);
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("button[type=submit]", form); btn.disabled = true;
      try { await onSubmit(Object.fromEntries(new FormData(form))); close(); } catch (err) { toast(err.message, true); btn.disabled = false; }
    });
  }
  const refreshAfter = async (id, msg) => { toast(msg); if (S.leadId === id) await openLead(id); render(); };

  function activityModal(id, type) {
    modal(type === "call" ? "Log a call" : "Add a note", `<label class="field">${type === "call" ? "Call outcome" : "Note"}<textarea name="text" rows="3" required maxlength="2000" placeholder="${type === "call" ? "Spoke to customer, wants 4-star hotels, will confirm tonight" : "…"}"></textarea></label>`,
      "Save", async (f) => { await post(`/api/leads/${id}/activities`, { type, text: f.text }); await refreshAfter(id, type === "call" ? "Call logged — SLA clock stopped" : "Note added"); });
  }
  function quoteModal(id, l = {}) {
    modal("Send quote", `<label class="field">Package<input name="package" required minlength="3" maxlength="200" value="${esc(l.quote_package || `${l.destination || ""} · 7 nights · ${l.pax || 2} pax`)}"></label>
      <label class="field">Total price (USD)<input name="amount" type="number" min="1" step="1" required value="${l.quote_amount || l.budget || ""}"></label>
      <p class="dim" style="margin:0;font-size:12.5px">n8n emails the quote, sends a WhatsApp heads-up and starts the 24 h / 72 h / 7 day follow-up sequence.</p>`,
      "Send quote", async (f) => { await post(`/api/leads/${id}/quote`, { package: f.package, amount: +f.amount }); await refreshAfter(id, "Quote sent — follow-up sequence started"); });
  }
  function bookModal(id, l = {}) {
    const start = l.travel_date || new Date(Date.now() + 30 * 864e5).toISOString().slice(0, 10);
    modal("Confirm booking", `<label class="field">Package<input name="package" maxlength="200" value="${esc(l.quote_package || "")}" placeholder="Package name"></label>
      <div class="row"><label class="field" style="flex:1">Total (USD)<input name="amount" type="number" min="1" required value="${l.quote_amount || l.budget || ""}"></label><label class="field" style="flex:1">Deposit paid<input name="paid" type="number" min="0" placeholder="30% if empty"></label></div>
      <div class="row"><label class="field" style="flex:1">Departure<input name="travel_start" type="date" required value="${start}"></label><label class="field" style="flex:1">Return<input name="travel_end" type="date" value="${l.return_date || ""}"></label></div>
      <p class="dim" style="margin:0;font-size:12.5px">n8n sends the confirmation, opens document tasks, then runs balance reminders, the pre-travel concierge and post-trip feedback automatically.</p>`,
      "Confirm booking", async (f) => {
        const body = { package: f.package || null, amount: +f.amount, travel_start: f.travel_start || null, travel_end: f.travel_end || null };
        if (f.paid) body.paid = +f.paid;
        await post(`/api/leads/${id}/book`, body); await refreshAfter(id, "Booking confirmed 🎉");
      });
  }
  function lostModal(id) {
    modal("Mark as lost", `<label class="field">Reason<select name="reason"><option>price</option><option>booked elsewhere</option><option>trip postponed</option><option>dates not available</option><option>not reachable</option></select></label>`,
      "Mark lost", async (f) => { await api(`/api/leads/${id}`, { method: "PATCH", body: JSON.stringify({ stage: "lost", lost_reason: f.reason }) }); await refreshAfter(id, "Lead marked lost"); });
  }
  function payModal(bid, bal) {
    modal("Record payment", `<label class="field">Amount (USD)<input name="amount" type="number" min="1" max="${bal}" step="0.01" required value="${bal}"></label>`,
      "Record", async (f) => { await post(`/api/bookings/${bid}/payments`, { amount: +f.amount }); await refreshAfter(S.leadId, "Payment recorded"); });
  }
  function newLeadModal() {
    modal("New lead", `<label class="field">Name<input name="name" required minlength="2" maxlength="120"></label>
      <div class="row"><label class="field" style="flex:1">Phone<input name="phone" placeholder="+1 212 555 0123"></label><label class="field" style="flex:1">Email<input name="email" type="email"></label></div>
      <div class="row"><label class="field" style="flex:1">Destination<input name="destination"></label><label class="field" style="flex:1">Type<select name="trip_type">${S.meta.trip_types.map((t) => `<option>${t}</option>`).join("")}</select></label></div>
      <div class="row"><label class="field" style="flex:1">Travel date<input name="travel_date" type="date"></label><label class="field" style="width:90px">Pax<input name="pax" type="number" min="1" max="50" value="2"></label><label class="field" style="flex:1">Budget (USD)<input name="budget" type="number" min="0"></label></div>
      <label class="field">Source<select name="source">${S.meta.sources.map((s) => `<option ${s === "phone" ? "selected" : ""}>${s}</option>`).join("")}</select></label>
      <p class="dim" style="margin:0;font-size:12.5px">Goes through the same n8n intake as the website: scoring, duplicate check, assignment and welcome messages.</p>`,
      "Create lead", async (f) => {
        const body = { name: f.name, source: f.source, trip_type: f.trip_type, pax: +f.pax || 1 };
        for (const k of ["phone", "email", "destination", "travel_date"]) if (f[k]) body[k] = f[k];
        if (f.budget) body.budget = +f.budget;
        await post("/api/leads", body);
        toast("Lead sent to n8n intake — it appears in a few seconds");
        setTimeout(render, 2500); setTimeout(render, 6000);
      });
  }

  // ------------------------------------------------------------------ routing & chrome
  const TITLES = { dashboard: "Dashboard", pipeline: "Pipeline", leads: "Leads", bookings: "Bookings", inbox: "Messages", tasks: "Tasks", automations: "Automations" };
  function go(route, params = {}) {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
    location.hash = `#/${route}${qs ? "?" + qs : ""}`;
  }
  async function render() {
    const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
    const parts = (path || "dashboard").split("/");
    const route = TITLES[parts[0]] ? parts[0] : "dashboard";
    S.route = route;
    $("#title").textContent = TITLES[route];
    $$("#nav a").forEach((a) => a.classList.toggle("on", a.dataset.r === route));
    $("#side").classList.remove("open");
    try { await VIEWS[route]($("#view"), new URLSearchParams(query || "")); }
    catch (err) { if (err.message !== "signed out") $("#view").innerHTML = `<div class="card empty">Could not load: ${esc(err.message)}</div>`; }
    if (route === "leads" && parts[1]) openLead(+parts[1]);
    chrome();
  }
  async function chrome() {
    try {
      const [tasks, errs, auto] = await Promise.all([api("/api/tasks?status=open"), api("/api/errors"), api("/api/automations")]);
      const overdue = tasks.filter((t) => new Date(t.due_at) < new Date()).length;
      $("#taskBadge").hidden = !overdue; $("#taskBadge").textContent = overdue;
      const open = errs.filter((e) => e.status !== "resolved").length;
      $("#errBadge").hidden = !open; $("#errBadge").textContent = open;
      const hb = auto.heartbeat, live = hb && (Date.now() - new Date(hb.at)) / 60000 < 11;
      $("#engDot").classList.toggle("on", !!live);
      $("#engText").textContent = live ? "n8n online" : "n8n idle (wakes on demand)";
    } catch { /* ignore */ }
  }
  window.addEventListener("hashchange", () => { if (!location.hash.startsWith("#/leads/") && drawer.classList.contains("open")) { drawer.classList.remove("open"); S.leadId = null; } render(); });
  $("#globalSearch").addEventListener("keydown", (e) => { if (e.key === "Enter") go("leads", { q: e.target.value.trim() }); });
  $("#menuBtn").addEventListener("click", () => $("#side").classList.toggle("open"));
  $("#logout").addEventListener("click", async () => { await post("/api/auth/logout"); location.href = "/login"; });
  $("#btnSimulate").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      const r = await post("/api/demo/enquiry");
      toast(`Enquiry from ${r.name} sent to n8n — watch it get scored, assigned and welcomed`);
      const check = async (n) => {
        const leads = await api(`/api/leads?q=${encodeURIComponent(r.email)}&limit=5`);
        if (leads.length) { render(); openLead(leads[0].id); return; }
        if (n > 0) setTimeout(() => check(n - 1), 1500);
        else toast("Still processing — the automation engine may be waking up. Refresh in a moment.");
      };
      setTimeout(() => check(14), 1500);
    } catch (err) { toast(err.message, true); }
    e.target.disabled = false;
  });

  (async function boot() {
    try {
      [S.me, S.meta] = await Promise.all([api("/api/me"), api("/api/meta")]);
    } catch { return; }
    S.meta.stages.forEach((s) => { STAGE[s.key] = s.label; });
    $("#userName").textContent = S.me.name;
    $("#avatar").textContent = S.me.name.split(" ").map((x) => x[0]).join("").slice(0, 2);
    if (!location.hash) location.hash = "#/dashboard";
    render();
    S.timer = setInterval(() => { if (!document.hidden && !$("#modalRoot").children.length && ["dashboard", "automations", "inbox", "tasks"].includes(S.route)) render(); }, 20000);
  })();
})();
