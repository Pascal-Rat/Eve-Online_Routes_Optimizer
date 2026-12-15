import { $, fmtNumber, fmtISK, fmtDuration } from "./display.js";
import { renderRoute } from "./route_view.js";

/** @typedef {import('./contracts').PlanPayload} Plan */
/** @typedef {import('./contracts').ExecutionPayload} Execution */
/** @typedef {import('./contracts').SnapshotSummary} Snapshot */

/** @param {Snapshot | null} snapshot */
export function renderSnapshot(snapshot) {
  $("#market").classList.toggle("scanned", !!snapshot);
  $("#scan-intro").classList.toggle("hidden", !!snapshot);
  $("#scan-result").classList.toggle("hidden", !snapshot);
  $("#market-actions").classList.toggle("hidden", !snapshot);
  $("#scan-button").classList.toggle("primary", !snapshot);
  $("#scan-button").textContent = snapshot ? "Rescan" : "Scan contracts";
  if (!snapshot) return;
  $("#metric-observed").textContent = fmtNumber(snapshot.contracts);
  updateSnapshotAge(snapshot);
}

/** @param {Snapshot | null} snapshot */
export function updateSnapshotAge(snapshot) {
  if (!snapshot) return;
  const age = Math.max(0, (Date.now() - Date.parse(snapshot.fetched_at)) / 1000);
  const scope = snapshot.region_names.length === 1 ? snapshot.region_names[0] : `${snapshot.region_ids.length} regions`;
  const when = age < 60 ? "just now" : age < 3600 ? `${Math.floor(age / 60)} min ago` : new Date(snapshot.fetched_at).toLocaleString();
  $("#metric-scope").textContent = `${scope} · scanned ${when}`;
}

/** @param {Plan} plan @param {boolean} hasStops */
function renderSummary(plan, hasStops) {
  const { summary, certificate: cert, scope, travel_legs: legs } = plan;
  const valid = cert.feasibility_verified;
  const optimal = cert.status === "proven_optimal";
  const limited = !cert.scope_untruncated;
  const badge = $("#proof-badge");
  badge.className = optimal && !limited ? "verified" : "caution";
  const labels = {
    proven_optimal: "Best reward",
    feasible_not_proven: "Higher reward possible",
    proven_infeasible: "No route fits",
    unknown: "Search unfinished",
  };
  badge.textContent = labels[cert.status] + (limited ? " · limited jobs" : "");
  const count = new Set(plan.route.map(step => step.contract_id)).size;
  $("#route-title").textContent = count ? `Route · ${count} contract${count === 1 ? "" : "s"}` : "Route";
  $("#totals").classList.toggle("hidden", !valid);
  const duration = summary.finish_seconds;
  $("#metric-reward").textContent = fmtISK(summary.total_reward_isk);
  $("#metric-reward").title = fmtISK(summary.total_reward_isk, false);
  $("#metric-rate").textContent = duration ? fmtISK(Number(summary.total_reward_isk) * 3600 / duration) : "—";
  $("#metric-duration").textContent = fmtDuration(duration);
  $("#metric-jumps").textContent = fmtNumber(legs.reduce((n, leg) => n + (leg.jump_count ?? 0), 0));

  const reason = {
    proven_optimal: "No combination of the jobs checked pays more under these settings.",
    feasible_not_proven: "This route fits your settings. More search time may find a better haul.",
    proven_infeasible: "The required stops or accepted jobs cannot all fit. Check flight time and deadlines.",
    unknown: "No route was verified. Try a longer search.",
  }[cert.status];
  $("#proof-claim").textContent = reason + (limited ? " The job limit excluded some contracts." : "");
  $("#proof-numbers").textContent = [
    `${scope.eligible_contracts} eligible jobs`,
    cert.best_bound_isk === null ? "" : `Reward ceiling ${fmtISK(cert.best_bound_isk, false)}`,
    `${cert.wall_time_seconds.toFixed(2)} s search`,
  ].filter(Boolean).join(" · ");
  $("#route-empty").classList.toggle("hidden", valid && hasStops);
  $("#route-empty").textContent = valid ? "No jobs selected. Try more flight time or different regions." : reason;
  $("#route-wrap").classList.toggle("hidden", !hasStops);
}

/** @param {Execution} execution */
function renderFlight(execution) {
  $("#exec-system").textContent = execution.current_system_name || String(execution.current_system_id);
  $("#exec-active").textContent = fmtNumber(execution.active_count);
  $("#exec-cargo").textContent = `${fmtNumber(execution.cargo_in_use_m3, 3)} m³`;
  $("#exec-collateral").textContent = fmtISK(execution.collateral_locked_isk);
  $("#exec-until").textContent = new Date(execution.session_deadline).toLocaleString();
  $("#execution-guidance").textContent = execution.horizon_expired
    ? "Flight time has ended. Add time to replan. Delivery deadlines stay fixed."
    : "Record each stop after you complete it in EVE.";
  $("#reset-execution").textContent = execution.can_end_safely ? "End trip" : "Forget trip";
  $("#reset-execution").classList.toggle("danger", !execution.can_end_safely);
}

/** @param {Plan | null} plan @param {Execution | null} execution @param {boolean} canApplyPlan */
export function renderTrip(plan, execution, canApplyPlan) {
  const flying = !!execution;
  $("#live-tools").classList.toggle("hidden", !flying);
  for (const selector of ["#market", "#trip-settings", "#flight-timing"]) {
    $(selector).classList.toggle("hidden", flying);
  }
  $(".advanced summary").textContent = flying ? "Search settings" : "Timing & limits";
  if (execution) renderFlight(execution);
  $("#route-card").classList.toggle("hidden", !plan);
  const hasStops = renderRoute(plan, execution, flying && canApplyPlan);
  if (plan) renderSummary(plan, hasStops);
  $("#commit-box").classList.toggle("hidden", !canApplyPlan || !hasStops);

  const locked = plan?.model.collateral_mode === "locked" && plan.summary.selected_contract_ids.length > 0;
  $("#locked-confirm-row").classList.toggle("hidden", !locked);
  $("#start-execution").textContent = flying ? "Apply new route" : "Start trip";
}
