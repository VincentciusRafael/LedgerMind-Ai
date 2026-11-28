const STATE_SEQUENCE = [
  "Idle", "Triggered", "Observing", "Reasoning", "Tool Selection",
  "Tool Execution", "Verification", "Recommendation", "Reporting", "Completed", "Archived"
];

const PAGE_TITLES = {
  dashboard: "Dashboard",
  transactions: "Transactions",
  budget: "Budget",
  recommendations: "Recommendations",
  insights: "Insights",
  monitor: "Agent Monitor",
  audit: "Audit Trail",
  settings: "Settings"
};

const state = {
  currentPage: "dashboard",
  selectedRunId: null,
  operationalMode: "ACTIVE",
  sse: null,
  refreshTimer: null
};

const fmtMoney = (cents) => `$${(Number(cents || 0) / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const fmtDate = (iso) => iso ? new Date(iso).toLocaleString() : "—";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || err.message || "Request failed");
  }
  return res.json();
}

function toast(msg) {
  const wrap = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

function setOperationalUI(mode, activeState = "Idle") {
  state.operationalMode = mode;
  const banner = document.getElementById("safe-halted-banner");
  const pill = document.getElementById("agent-pill");
  if (mode === "SAFE_HALTED") {
    banner.classList.remove("hidden");
    pill.className = "status-pill status-halted";
    pill.textContent = "⛔ Agent: SAFE_HALTED";
  } else if (activeState && activeState !== "Idle" && activeState !== "Completed") {
    banner.classList.add("hidden");
    pill.className = "status-pill status-running";
    pill.textContent = `● Agent: ${activeState}`;
  } else {
    banner.classList.add("hidden");
    pill.className = "status-pill status-idle";
    pill.textContent = "● Agent: Watching";
  }
}

function scheduleRefresh() {
  clearTimeout(state.refreshTimer);
  state.refreshTimer = setTimeout(() => {
    renderCurrentPage();
    refreshTopbarBadges();
  }, 250);
}

function connectSSE() {
  if (state.sse) state.sse.close();
  const es = new EventSource("/api/v1/monitor/stream");
  const handleEvent = (ev) => {
    try {
      const payload = JSON.parse(ev.data);
      if (payload.event_type === "kill_switch.activated") {
        setOperationalUI("SAFE_HALTED", "Cancelled");
      } else if (payload.event_type === "kill_switch.resumed") {
        setOperationalUI("ACTIVE", "Idle");
      } else if (payload.workflow_state) {
        setOperationalUI(state.operationalMode, payload.workflow_state);
      }
      scheduleRefresh();
    } catch {}
  };
  ["run.state_changed", "tool.started", "tool.completed", "policy.blocked",
   "dashboard.updated", "run.completed", "run.failed", "run.cancelled",
   "kill_switch.activated", "kill_switch.resumed"].forEach((t) => es.addEventListener(t, handleEvent));
  state.sse = es;
}

async function refreshTopbarBadges() {
  try {
    const sys = await api("/api/v1/system/status");
    setOperationalUI(sys.operational_mode);
    const notifs = await api("/api/v1/notifications");
    const unread = notifs.filter((n) => !n.is_read && n.delivery_status === "DELIVERED");
    const badge = document.getElementById("notif-badge");
    badge.textContent = unread.length;
    badge.classList.toggle("hidden", unread.length === 0);

    const panel = document.getElementById("notif-panel");
    panel.innerHTML = notifs.length
      ? notifs.slice(0, 8).map((n) => `
          <button class="menu-item ${!n.is_read ? "unread" : ""}" data-notif-id="${esc(n.id)}" data-notif-read="${n.is_read ? "1" : "0"}">
            <div class="menu-item-title">${esc(n.title)} <span class="pill pill-${esc(n.delivery_status === "DELIVERED" ? "LOW" : "MEDIUM")}">${esc(n.delivery_status)}</span></div>
            <div class="menu-item-desc">${esc(n.body)}</div>
          </button>`).join("")
      : `<div class="menu-item"><div class="menu-item-desc">No notifications yet.</div></div>`;
    panel.querySelectorAll("[data-notif-id]").forEach((item) => {
      item.addEventListener("click", async () => {
        if (item.dataset.notifRead === "1") return;
        try {
          await api(`/api/v1/notifications/${item.dataset.notifId}/read`, { method: "POST" });
          await refreshTopbarBadges();
          if (state.currentPage === "dashboard") renderCurrentPage();
        } catch (err) {
          toast(err.message);
        }
      });
    });
  } catch {}
}

function navigate(page, runId = null) {
  state.currentPage = page;
  if (runId) state.selectedRunId = runId;
  document.getElementById("page-title").textContent = PAGE_TITLES[page] || page;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.page === page);
  });
  renderCurrentPage();
}

async function renderCurrentPage() {
  const root = document.getElementById("page-root");
  try {
    if (state.currentPage === "dashboard") await renderDashboard(root);
    else if (state.currentPage === "transactions") await renderTransactions(root);
    else if (state.currentPage === "budget") await renderBudget(root);
    else if (state.currentPage === "recommendations") await renderRecommendations(root);
    else if (state.currentPage === "insights") await renderInsights(root);
    else if (state.currentPage === "monitor") await renderMonitor(root);
    else if (state.currentPage === "audit") await renderAudit(root);
    else if (state.currentPage === "settings") await renderSettings(root);
  } catch (err) {
    root.innerHTML = `<div class="card">Error loading view: ${esc(err.message)}</div>`;
  }
}

async function renderDashboard(root) {
  const d = await api("/api/v1/dashboard/summary");
  setOperationalUI(d.operational_mode);

  const budgetBars = d.budgets.map((b) => {
    const pct = Math.min(100, Number(b.pct_consumed));
    const fillClass = pct >= 85 ? "danger" : pct >= 70 ? "warn" : "";
    return `
      <div style="margin-bottom:14px;">
        <div style="display:flex;justify-content:space-between;font-size:13px;">
          <strong>${esc(b.category_name)}</strong>
          <span class="num">${fmtMoney(b.spent_cents)} / ${fmtMoney(b.limit_cents)} (${esc(b.pct_consumed)}%)</span>
        </div>
        <div class="progress-wrap">
          <div class="progress-fill ${fillClass}" style="width:${pct}%"></div>
          <div class="pace-tick" style="left:${Math.min(100, Number(b.pct_cycle_elapsed))}%" title="Expected pace today (${esc(b.pct_cycle_elapsed)}%)"></div>
        </div>
        <div class="kpi-sub">Forecast: ${fmtMoney(b.projected_total_cents)} ${b.projected_overrun_pct && Number(b.projected_overrun_pct) > 0 ? `(projected +${esc(b.projected_overrun_pct)}%)` : ""}</div>
      </div>`;
  }).join("");

  const recsHtml = d.latest_recommendations.length
    ? d.latest_recommendations.map((r) => `
        <div style="padding:12px 0;border-bottom:1px solid #f1f5f9;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <span class="pill pill-${esc(r.severity)}">${esc(r.severity)} · ${esc(r.category_tag)}</span>
            <span class="kpi-sub">Confidence: ${Math.round(r.confidence_score * 100)}%</span>
          </div>
          <div style="font-weight:700;margin:6px 0 4px;">${esc(r.title)}</div>
          <div style="font-size:13px;color:#334155;">${esc(r.summary_message)}</div>
          <div style="margin-top:6px;">
            <button class="link-btn" data-inspect-run="${esc(r.run_id)}">Inspect Trace (${esc(r.run_id.slice(0, 8))}) →</button>
          </div>
        </div>`).join("")
    : `<div class="kpi-sub">No active risk briefings. LedgerMind AI is watching quietly.</div>`;

  root.innerHTML = `
    <div class="grid-4">
      <div class="card">
        <div class="kpi-label">Overall Risk Level</div>
        <div class="kpi-value"><span class="pill pill-${esc(d.overall_risk_level)}" style="font-size:16px;padding:4px 12px;">${esc(d.overall_risk_level)}</span></div>
        <div class="kpi-sub">Day ${d.cycle_days_elapsed} · ${d.cycle_days_remaining} days remaining</div>
      </div>
      <div class="card">
        <div class="kpi-label">Total Cycle Spend</div>
        <div class="kpi-value num">${fmtMoney(d.total_spent_cents)}</div>
        <div class="kpi-sub">of ${fmtMoney(d.total_budget_cents)} monthly cap</div>
      </div>
      <div class="card">
        <div class="kpi-label">End-of-Month Forecast</div>
        <div class="kpi-value num">${fmtMoney(d.total_projected_cents)}</div>
        <div class="kpi-sub">Cycle ${esc(d.pct_cycle_elapsed)}% elapsed</div>
      </div>
      <div class="card">
        <div class="kpi-label">Active Briefings</div>
        <div class="kpi-value num">${d.active_recommendations_count}</div>
        <div class="kpi-sub">${d.unread_notifications_count} unread alerts</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Proactive Agent Briefings</h3></div>
        ${recsHtml}
      </div>
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Category Burn Pace</h3>
          <span class="kpi-sub">Vertical marker = ideal pace</span>
        </div>
        ${budgetBars}
      </div>
    </div>

    <div class="card">
      <div class="card-header"><h3 class="card-title">Recent Autonomous Evaluations</h3></div>
      <table>
        <thead><tr><th>Merchant</th><th>Category</th><th>Amount</th><th>Status</th><th>Risk</th><th>Trace</th></tr></thead>
        <tbody>
          ${d.recent_transactions.map((t) => `
            <tr>
              <td><strong>${esc(t.merchant_canonical || t.merchant_raw)}</strong><div class="kpi-sub mono">${esc(t.merchant_raw)}</div></td>
              <td>${esc(t.category_name || "Pending")}</td>
              <td class="num">${esc(t.amount_display)}</td>
              <td><span class="pill pill-${esc(t.processing_status)}">${esc(t.processing_status)}</span></td>
              <td>${t.risk_level ? `<span class="pill pill-${esc(t.risk_level)}">${esc(t.risk_level)}</span>` : "—"}</td>
              <td>${t.linked_run_id ? `<button class="link-btn" data-inspect-run="${esc(t.linked_run_id)}">Inspect →</button>` : "—"}</td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div>`;

  root.querySelectorAll("[data-inspect-run]").forEach((b) =>
    b.addEventListener("click", () => navigate("audit", b.dataset.inspectRun))
  );
}

async function renderTransactions(root) {
  const [txs, cats] = await Promise.all([api("/api/v1/transactions"), api("/api/v1/categories")]);
  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <h3 class="card-title">Normalized Transaction Ledger (${txs.length})</h3>
        <span class="kpi-sub">Append-only ledger — records cannot be deleted</span>
      </div>
      <table>
        <thead><tr><th>Occurred</th><th>Merchant</th><th>Category</th><th>Amount</th><th>Status</th><th>Trace</th></tr></thead>
        <tbody>
          ${txs.map((t) => `
            <tr>
              <td class="kpi-sub">${fmtDate(t.occurred_at)}</td>
              <td>
                <strong>${esc(t.merchant_canonical || t.merchant_raw)}</strong>
                ${t.is_recurring ? `<span class="pill pill-INFO">Recurring</span>` : ""}
                ${t.needs_review ? `<span class="pill pill-MEDIUM">Needs Review</span>` : ""}
                <div class="kpi-sub mono">${esc(t.merchant_raw)}</div>
              </td>
              <td>
                <select data-cat-override="${esc(t.id)}" style="padding:4px 6px;border:1px solid var(--border);border-radius:6px;">
                  ${cats.map((c) => `<option value="${esc(c.id)}" ${c.id === t.category_id ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
                </select>
                <div class="kpi-sub">Conf: ${t.categorization_confidence != null ? Math.round(t.categorization_confidence * 100) + "%" : "—"}</div>
              </td>
              <td class="num"><strong>${esc(t.amount_display)}</strong></td>
              <td><span class="pill pill-${esc(t.processing_status)}">${esc(t.processing_status)}</span></td>
              <td>${t.linked_run_id ? `<button class="link-btn" data-inspect-run="${esc(t.linked_run_id)}">${esc(t.linked_run_id.slice(0, 8))} →</button>` : "—"}</td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div>`;

  root.querySelectorAll("[data-cat-override]").forEach((sel) => {
    sel.addEventListener("change", async () => {
      try {
        await api(`/api/v1/transactions/${sel.dataset.catOverride}/category`, {
          method: "PATCH",
          body: JSON.stringify({ category_id: sel.value, remember_merchant_mapping: true })
        });
        toast("Category updated & remembered in Antigravity memory.");
        renderTransactions(root);
      } catch (err) {
        toast(err.message);
      }
    });
  });
  root.querySelectorAll("[data-inspect-run]").forEach((b) =>
    b.addEventListener("click", () => navigate("audit", b.dataset.inspectRun))
  );
}

async function renderBudget(root) {
  const budgets = await api("/api/v1/budgets");
  root.innerHTML = `
    <div class="grid-2">
      ${budgets.map((b) => `
        <div class="card">
          <div class="card-header">
            <h3 class="card-title">${esc(b.category_name)}</h3>
            <span class="pill pill-${esc(b.risk_level)}">${esc(b.risk_level)}</span>
          </div>
          <div class="num" style="font-size:20px;font-weight:700;">${fmtMoney(b.spent_cents)} spent <span class="kpi-sub">/ ${fmtMoney(b.limit_cents)}</span></div>
          <div class="progress-wrap">
            <div class="progress-fill ${Number(b.pct_consumed) >= 85 ? "danger" : Number(b.pct_consumed) >= 70 ? "warn" : ""}" style="width:${Math.min(100, Number(b.pct_consumed))}%"></div>
            <div class="pace-tick" style="left:${Math.min(100, Number(b.pct_cycle_elapsed))}%"></div>
          </div>
          <div class="kpi-sub">Remaining: ${fmtMoney(b.remaining_cents)} · Pace: ${esc(b.pace_ratio)}x · Forecast: ${fmtMoney(b.projected_total_cents)}</div>
          <div style="margin-top:12px;display:flex;gap:8px;align-items:center;">
            <input type="number" step="10" min="10" value="${(b.limit_cents / 100).toFixed(0)}" data-budget-input="${esc(b.category_id)}" style="width:110px;padding:6px;border:1px solid var(--border);border-radius:6px;" />
            <button class="btn btn-secondary btn-sm" data-budget-save="${esc(b.category_id)}">Update Cap ($)</button>
          </div>
        </div>`).join("")}
    </div>`;

  root.querySelectorAll("[data-budget-save]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cid = btn.dataset.budgetSave;
      const val = Number(root.querySelector(`[data-budget-input="${cid}"]`).value);
      if (!Number.isFinite(val) || val <= 0) {
        toast("Please enter a positive budget amount.");
        return;
      }
      try {
        await api(`/api/v1/budgets/${cid}`, {
          method: "PUT",
          body: JSON.stringify({ limit_cents: Math.round(val * 100) })
        });
        toast("Budget cap updated.");
        renderBudget(root);
      } catch (err) {
        toast(err.message);
      }
    });
  });
}

async function renderRecommendations(root) {
  const recs = await api("/api/v1/recommendations");
  root.innerHTML = recs.length
    ? recs.map((r) => `
        <div class="card">
          <div class="card-header">
            <div>
              <span class="pill pill-${esc(r.severity)}">${esc(r.severity)}</span>
              <span class="pill pill-INFO">${esc(r.category_tag)}</span>
              <span class="pill pill-INFO">Status: ${esc(r.user_feedback_status)}</span>
            </div>
            <span class="kpi-sub">Confidence: ${Math.round(r.confidence_score * 100)}%</span>
          </div>
          <h3 style="margin:6px 0;">${esc(r.title)}</h3>
          <p style="margin:4px 0 10px;">${esc(r.summary_message)}</p>
          <div style="background:#f8fafc;border:1px solid var(--border);border-radius:8px;padding:10px;margin-bottom:10px;">
            <div style="font-weight:700;font-size:12px;color:var(--muted);text-transform:uppercase;">Why LedgerMind Generated This</div>
            <div style="font-size:13px;margin-top:4px;">${esc(r.reasoning_why)}</div>
            <div style="font-size:13px;margin-top:6px;"><strong>Suggested Action:</strong> ${esc(r.suggested_action)}</div>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
            <div style="display:flex;gap:8px;">
              <button class="btn btn-primary btn-sm" data-fb="${esc(r.id)}:ACTED">Mark Acted</button>
              <button class="btn btn-secondary btn-sm" data-fb="${esc(r.id)}:ACKNOWLEDGED">Acknowledge</button>
              <button class="btn btn-secondary btn-sm" data-fb="${esc(r.id)}:DISMISSED">Dismiss</button>
            </div>
            <button class="link-btn" data-inspect-run="${esc(r.run_id)}">Inspect Full Audit Trace →</button>
          </div>
        </div>`).join("")
    : `<div class="card">No proactive recommendations yet. Trigger a scenario from <strong>Demo Scenarios</strong> above!</div>`;

  root.querySelectorAll("[data-fb]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const [id, statusVal] = btn.dataset.fb.split(":");
      try {
        await api(`/api/v1/recommendations/${id}/feedback`, {
          method: "POST",
          body: JSON.stringify({ feedback_status: statusVal })
        });
        toast(`Marked ${statusVal}`);
        renderRecommendations(root);
      } catch (err) {
        toast(err.message);
      }
    });
  });
  root.querySelectorAll("[data-inspect-run]").forEach((b) =>
    b.addEventListener("click", () => navigate("audit", b.dataset.inspectRun))
  );
}

async function renderInsights(root) {
  const ins = await api("/api/v1/insights");
  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Month-over-Month Category Trends</h3></div>
        <table>
          <thead><tr><th>Category</th><th>Current</th><th>Prior Same-Day</th><th>MoM Delta</th></tr></thead>
          <tbody>
            ${ins.trends.map((t) => `
              <tr>
                <td><strong>${esc(t.category_name)}</strong></td>
                <td class="num">${fmtMoney(t.current_period_cents)}</td>
                <td class="num">${fmtMoney(t.prior_month_same_day_cents)}</td>
                <td>${t.mom_delta_pct != null ? `<span class="pill ${Number(t.mom_delta_pct) >= 25 ? "pill-HIGH" : "pill-LOW"}">${Number(t.mom_delta_pct) > 0 ? "+" : ""}${esc(t.mom_delta_pct)}%</span>` : `<span class="kpi-sub">${esc(t.baseline_status)}</span>`}</td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">End-of-Cycle Spend Forecasts</h3></div>
        <table>
          <thead><tr><th>Category</th><th>Budget</th><th>Projected</th><th>Overrun Risk</th></tr></thead>
          <tbody>
            ${ins.forecasts.map((f) => `
              <tr>
                <td><strong>${esc(f.category_name)}</strong></td>
                <td class="num">${fmtMoney(f.limit_cents)}</td>
                <td class="num">${fmtMoney(f.projected_total_cents)}</td>
                <td>${f.projected_overrun_pct != null && Number(f.projected_overrun_pct) > 0 ? `<span class="pill pill-HIGH">+${esc(f.projected_overrun_pct)}%</span>` : `<span class="pill pill-LOW">On Track</span>`}</td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
    </div>
    <div class="card">
      <div class="card-header"><h3 class="card-title">Recurring &amp; Dormant Subscription Watchlist</h3></div>
      ${ins.subscriptions.length ? `
        <table>
          <thead><tr><th>Merchant</th><th>Amount</th><th>Last Billed</th><th>Last Engagement</th><th>Status</th></tr></thead>
          <tbody>
            ${ins.subscriptions.map((s) => `
              <tr>
                <td><strong>${esc(s.merchant_canonical)}</strong></td>
                <td class="num">${fmtMoney(s.amount_cents)}</td>
                <td class="kpi-sub">${fmtDate(s.last_billed_at)}</td>
                <td class="kpi-sub">${s.days_inactive != null ? `${s.days_inactive} days ago` : "No telemetry"}</td>
                <td>${s.dormant_flagged ? `<span class="pill pill-HIGH">Unused 3+ Months</span>` : `<span class="pill pill-LOW">Active</span>`}</td>
              </tr>`).join("")}
          </tbody>
        </table>` : `<div class="kpi-sub">No recurring subscriptions recorded yet.</div>`}
    </div>`;
}

async function renderMonitor(root) {
  const m = await api("/api/v1/monitor/snapshot");
  setOperationalUI(m.operational_mode, m.active_run ? m.active_run.current_state : "Idle");
  const currentState = m.active_run ? m.active_run.current_state : (m.recent_runs[0]?.current_state || "Idle");

  root.innerHTML = `
    <div class="card">
      <div class="card-header">
        <h3 class="card-title">Live Antigravity State Machine</h3>
        <span class="kpi-sub">Workflow: ${m.active_run ? esc(m.active_run.agent_id) : "Waiting for TransactionReceived"} · Current Tool: <strong>${esc(m.active_run?.current_tool || "None")}</strong></span>
      </div>
      <div class="stepper">
        ${STATE_SEQUENCE.map((st) => `<div class="step-node ${st === currentState ? "active" : ""}">${esc(st)}</div>`).join("")}
        ${currentState === "Cancelled" || currentState === "Failed" ? `<div class="step-node cancelled">${esc(currentState)}</div>` : ""}
      </div>
      <div class="grid-4">
        <div><div class="kpi-label">Success Rate</div><div class="kpi-value num">${m.aggregate_metrics.success_rate_pct}%</div></div>
        <div><div class="kpi-label">Avg Duration</div><div class="kpi-value num">${m.aggregate_metrics.avg_duration_ms} ms</div></div>
        <div><div class="kpi-label">Tokens (In / Out)</div><div class="kpi-value num">${m.aggregate_metrics.total_input_tokens} / ${m.aggregate_metrics.total_output_tokens}</div></div>
        <div><div class="kpi-label">Errors / Policy Blocks</div><div class="kpi-value num">${m.aggregate_metrics.failed_runs} / ${m.aggregate_metrics.policy_blocked_count}</div></div>
      </div>
      <div class="kpi-sub" style="margin-top:10px;">
        Current Budget Consumed: <strong>${esc(m.current_budget_pct)}%</strong> · Risk Level: <span class="pill pill-${esc(m.overall_risk_level)}">${esc(m.overall_risk_level)}</span> · Queue Depth: <strong>${m.aggregate_metrics.queue_depth}</strong>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Real-Time Execution Timeline</h3></div>
        <div class="timeline-list">
          ${m.recent_timeline.map((ev) => `
            <div class="timeline-row">
              <div>
                <span class="pill pill-${esc(ev.severity)}">${esc(ev.event_type)}</span>
                <span style="margin-left:6px;">${esc(ev.message)}</span>
              </div>
              <span class="kpi-sub mono">${new Date(ev.timestamp).toLocaleTimeString()}</span>
            </div>`).join("") || `<div class="kpi-sub">No live events yet.</div>`}
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">Recent Agent Runs</h3></div>
        <table>
          <thead><tr><th>Run ID</th><th>State</th><th>Duration</th><th>Risk</th><th>Trace</th></tr></thead>
          <tbody>
            ${m.recent_runs.map((r) => `
              <tr>
                <td class="mono">${esc(r.id.slice(0, 8))}</td>
                <td><span class="pill pill-${esc(r.current_state)}">${esc(r.current_state)}</span></td>
                <td class="num">${r.duration_ms} ms</td>
                <td><span class="pill pill-${esc(r.risk_level)}">${esc(r.risk_level)}</span></td>
                <td><button class="link-btn" data-inspect-run="${esc(r.id)}">Audit →</button></td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
    </div>`;

  root.querySelectorAll("[data-inspect-run]").forEach((b) =>
    b.addEventListener("click", () => navigate("audit", b.dataset.inspectRun))
  );
}

async function renderAudit(root) {
  const [runs, sysEvents] = await Promise.all([api("/api/v1/audit/runs"), api("/api/v1/audit/system-events")]);
  if (!state.selectedRunId && runs.length) state.selectedRunId = runs[0].id;
  const detail = state.selectedRunId ? await api(`/api/v1/audit/runs/${state.selectedRunId}`).catch(() => null) : null;

  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Reproducible Runs (${runs.length})</h3></div>
        <table>
          <thead><tr><th>Started</th><th>Run ID</th><th>State</th><th>Risk</th><th></th></tr></thead>
          <tbody>
            ${runs.slice(0, 20).map((r) => `
              <tr>
                <td class="kpi-sub">${new Date(r.started_at).toLocaleTimeString()}</td>
                <td class="mono">${esc(r.id.slice(0, 8))}</td>
                <td><span class="pill pill-${esc(r.current_state)}">${esc(r.current_state)}</span></td>
                <td><span class="pill pill-${esc(r.risk_level)}">${esc(r.risk_level)}</span></td>
                <td><button class="link-btn" data-pick-run="${esc(r.id)}">View</button></td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>

      <div class="card">
        <div class="card-header"><h3 class="card-title">Security &amp; System Events</h3></div>
        <div class="timeline-list">
          ${sysEvents.slice(0, 20).map((e) => `
            <div class="timeline-row">
              <div><span class="pill pill-${esc(e.severity)}">${esc(e.event_type)}</span> ${esc(e.message)}</div>
              <span class="kpi-sub mono">${new Date(e.created_at).toLocaleTimeString()}</span>
            </div>`).join("") || `<div class="kpi-sub">No system events recorded.</div>`}
        </div>
      </div>
    </div>

    ${detail ? `
      <div class="card">
        <div class="card-header">
          <div>
            <h3 class="card-title">Forensic Trace: <span class="mono">${esc(detail.run.id)}</span></h3>
            <div class="kpi-sub">Provider: ${esc(detail.run.llm_provider)} (${esc(detail.run.llm_model)}) · Tokens: ${detail.run.input_tokens}/${detail.run.output_tokens} · Duration: ${detail.run.duration_ms}ms</div>
          </div>
          <a class="btn btn-secondary btn-sm" href="/api/v1/audit/runs/${esc(detail.run.id)}/export" target="_blank">Download JSON Trace</a>
        </div>
        ${detail.steps.map((s) => `
          <div style="border:1px solid var(--border);border-radius:8px;padding:12px;margin-bottom:10px;">
            <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
              <div>
                <strong>#${s.step_index} ${esc(s.selected_tool)}</strong>
                <span class="pill pill-${esc(s.policy_tier)}">${esc(s.policy_tier)}</span>
                <span class="pill pill-${esc(s.policy_decision)}">${esc(s.policy_decision)}</span>
                <span class="pill pill-${esc(s.status === "BLOCKED_BY_POLICY" ? "BLOCKED" : "COMPLETED")}">${esc(s.status)}</span>
              </div>
              <span class="kpi-sub mono">${s.execution_time_ms}ms · Decision: ${esc(s.decision)}${s.confidence_score != null ? ` · Conf: ${s.confidence_score}` : ""}</span>
            </div>
            <div style="margin-top:6px;font-size:13px;">${esc(s.reasoning_summary)}</div>
            <details style="margin-top:6px;">
              <summary class="link-btn">Inspect Input &amp; Output JSON</summary>
              <pre class="json-box">${esc(JSON.stringify({ input: s.tool_input_json, output: s.tool_output_json }, null, 2))}</pre>
            </details>
          </div>`).join("")}
      </div>` : ""}`;

  root.querySelectorAll("[data-pick-run]").forEach((b) =>
    b.addEventListener("click", () => {
      state.selectedRunId = b.dataset.pickRun;
      renderAudit(root);
    })
  );
}

async function renderSettings(root) {
  const [cfg, policies] = await Promise.all([api("/api/v1/settings"), api("/api/v1/safety/policies")]);
  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Agent Preferences &amp; Runtime</h3></div>
        <div class="form-stack">
          <label>Sensitivity Profile
            <select id="set-sensitivity">
              ${["CONSERVATIVE", "BALANCED", "STRICT"].map((p) => `<option value="${p}" ${cfg.sensitivity_profile === p ? "selected" : ""}>${p}</option>`).join("")}
            </select>
          </label>
          <label class="checkbox-row">
            <input type="checkbox" id="set-quiet" ${cfg.quiet_hours_enabled ? "checked" : ""} />
            <span>Enable Quiet Hours (${cfg.quiet_hours_start}:00–${cfg.quiet_hours_end}:00 UTC)</span>
          </label>
          <label class="checkbox-row">
            <input type="checkbox" id="set-demo-bypass" ${cfg.bypass_quiet_hours_in_demo ? "checked" : ""} />
            <span>Bypass Quiet Hours during Demo Evaluation</span>
          </label>
          <div class="kpi-sub">Active LLM Adapter: <strong>${esc(cfg.llm_provider)}</strong> (${esc(cfg.llm_model)})</div>
          <div><button id="save-settings-btn" class="btn btn-primary">Save Preferences</button></div>
        </div>
      </div>

      <div class="card">
        <div class="card-header"><h3 class="card-title">Emergency Kill Switch Control</h3></div>
        <p class="kpi-sub">Immediately halts all running workflows, cancels queued transactions, writes an audit cancellation entry, and holds the system in <strong>SAFE_HALTED</strong> mode.</p>
        <div style="display:flex;gap:10px;margin-top:12px;">
          <button id="settings-stop-btn" class="btn btn-danger" ${cfg.kill_switch_active ? "disabled" : ""}>⛔ Activate Kill Switch</button>
          <button id="settings-resume-btn" class="btn btn-primary" ${!cfg.kill_switch_active ? "disabled" : ""}>Resume &amp; Re-queue Cancelled</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-header"><h3 class="card-title">Policy Engine Guardrail Matrix (Immutable Architecture)</h3></div>
      <table>
        <thead><tr><th>Tool / Pattern</th><th>Policy Tier</th><th>Enforcement Rule</th></tr></thead>
        <tbody>
          ${policies.map((p) => `
            <tr>
              <td class="mono">${esc(p.tool_or_pattern)}</td>
              <td><span class="pill pill-${esc(p.tier)}">${esc(p.tier)}</span></td>
              <td>${esc(p.description)}</td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div>`;

  document.getElementById("save-settings-btn").addEventListener("click", async () => {
    try {
      await api("/api/v1/settings", {
        method: "PUT",
        body: JSON.stringify({
          sensitivity_profile: document.getElementById("set-sensitivity").value,
          quiet_hours_enabled: document.getElementById("set-quiet").checked,
          bypass_quiet_hours_in_demo: document.getElementById("set-demo-bypass").checked
        })
      });
      toast("Settings saved.");
    } catch (err) {
      toast(err.message);
    }
  });

  document.getElementById("settings-stop-btn").addEventListener("click", async () => {
    try {
      const res = await api("/api/v1/kill-switch/activate", { method: "POST", body: JSON.stringify({ reason: "Operator emergency stop from Settings" }) });
      setOperationalUI("SAFE_HALTED", "Cancelled");
      toast(res.message);
      renderSettings(root);
    } catch (err) {
      toast(err.message);
    }
  });

  document.getElementById("settings-resume-btn").addEventListener("click", async () => {
    try {
      const res = await api("/api/v1/kill-switch/resume", { method: "POST", body: JSON.stringify({ operator_note: "Resumed from Settings", requeue_cancelled_txs: true }) });
      setOperationalUI("ACTIVE", "Idle");
      toast(res.message);
      renderSettings(root);
    } catch (err) {
      toast(err.message);
    }
  });
}

async function initDemoMenu() {
  const scenarios = await api("/api/v1/demo/scenarios");
  const menu = document.getElementById("demo-menu");
  menu.innerHTML = scenarios.map((s) => `
    <button class="menu-item" data-scenario="${esc(s.scenario_id)}">
      <div class="menu-item-title">${esc(s.title)}</div>
      <div class="menu-item-desc">${esc(s.expected_outcome)}</div>
    </button>`).join("");

  menu.querySelectorAll("[data-scenario]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      menu.classList.add("hidden");
      try {
        const res = await api(`/api/v1/demo/scenarios/${btn.dataset.scenario}/run`, { method: "POST" });
        toast(res.message);
        scheduleRefresh();
      } catch (err) {
        toast(err.message);
      }
    });
  });
}

function wireChrome() {
  document.querySelectorAll(".nav-item").forEach((btn) =>
    btn.addEventListener("click", () => navigate(btn.dataset.page))
  );

  const demoBtn = document.getElementById("demo-menu-btn");
  const demoMenu = document.getElementById("demo-menu");
  demoBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    demoMenu.classList.toggle("hidden");
    document.getElementById("notif-panel").classList.add("hidden");
  });

  const notifBtn = document.getElementById("notif-btn");
  const notifPanel = document.getElementById("notif-panel");
  notifBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    notifPanel.classList.toggle("hidden");
    demoMenu.classList.add("hidden");
  });

  document.addEventListener("click", () => {
    demoMenu.classList.add("hidden");
    notifPanel.classList.add("hidden");
  });

  document.getElementById("kill-switch-btn").addEventListener("click", async () => {
    try {
      const res = await api("/api/v1/kill-switch/activate", {
        method: "POST",
        body: JSON.stringify({ reason: "Global header Emergency Stop clicked" })
      });
      setOperationalUI("SAFE_HALTED", "Cancelled");
      toast(res.message);
      scheduleRefresh();
    } catch (err) {
      toast(err.message);
    }
  });

  document.getElementById("banner-resume-btn").addEventListener("click", () => navigate("settings"));

  const modal = document.getElementById("tx-modal");
  document.getElementById("inject-tx-btn").addEventListener("click", () => modal.classList.remove("hidden"));
  document.getElementById("tx-modal-close").addEventListener("click", () => modal.classList.add("hidden"));
  document.getElementById("tx-cancel-btn").addEventListener("click", () => modal.classList.add("hidden"));

  document.getElementById("tx-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const merchant = document.getElementById("tx-merchant").value.trim();
    const amountCents = Math.round(Number(document.getElementById("tx-amount").value) * 100);
    const isRecurring = document.getElementById("tx-recurring").checked;
    if (!merchant || !Number.isFinite(amountCents) || amountCents <= 0) {
      toast("Enter a valid merchant and positive amount.");
      return;
    }
    try {
      await api("/api/v1/transactions", {
        method: "POST",
        body: JSON.stringify({
          external_tx_id: `manual_${Date.now()}`,
          amount_cents: amountCents,
          currency: "USD",
          merchant_raw: merchant,
          occurred_at: new Date().toISOString(),
          is_recurring: isRecurring
        })
      });
      modal.classList.add("hidden");
      toast(`Ingested ${merchant} (${fmtMoney(amountCents)}) — agent triggered!`);
      scheduleRefresh();
    } catch (err) {
      toast(err.message);
    }
  });
}

(async function boot() {
  wireChrome();
  await initDemoMenu();
  await refreshTopbarBadges();
  connectSSE();
  await renderCurrentPage();
})();
