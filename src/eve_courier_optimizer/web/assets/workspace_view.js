import { $, fmtNumber, fmtISK, fmtDuration } from "./display.js";
import { renderProof, renderRoute, renderCommitments } from "./route_view.js";

/** @typedef {import('./contracts').PlanPayload} Plan */
/** @typedef {import('./contracts').ExecutionPayload} Execution */
/** @typedef {import('./contracts').SnapshotSummary} Snapshot */

/** @param {string} stage */
export function setWorkflow(stage) {
  const order = ["scan", "rank", "solve", "run"];
  const current = order.indexOf(stage);
  order.forEach((name, index) => {
    const node = $(`#step-${name}`);
    node.classList.toggle("done", index < current);
    node.classList.toggle("active", index === current);
  });
}

/** @param {Snapshot | null} snapshot */
export function renderSnapshot(snapshot) {
  if (!snapshot) {
    $("#snapshot-pill").textContent = "No snapshot";
    $("#metric-observed").textContent = "--";
    $("#metric-scope").textContent = "Scan a region to establish scope";
    return;
  }
  const regionNames = snapshot.region_names || [];
  const names = regionNames.length > 4
    ? `${regionNames.length} regions`
    : (regionNames.join(", ") || snapshot.region_ids.join(", "));
  updateSnapshotAge(snapshot);
  $("#metric-observed").textContent = fmtNumber(snapshot.contracts);
  $("#metric-scope").textContent = `${names} · observed ${new Date(snapshot.fetched_at).toLocaleString()}`;
}

/** @param {Snapshot | null} snapshot */
export function updateSnapshotAge(snapshot) {
  if (!snapshot) return;
  const fetchedAt = Date.parse(snapshot.fetched_at);
  const ageSeconds = Number.isFinite(fetchedAt)
    ? Math.max(0, (Date.now() - fetchedAt) / 1000)
    : snapshot.age_seconds;
  $("#snapshot-pill").textContent = `${fmtNumber(snapshot.contracts)} couriers · ${fmtDuration(ageSeconds)} old`;
}

/** @param {Plan | null} plan */
function renderPlanSummary(plan) {
  if (!plan) {
    $("#metric-reward").textContent = "--";
    $("#metric-selected").textContent = "No route solved yet";
    $("#metric-duration").textContent = "--";
    $("#metric-route").textContent = "Modelled from your timing inputs";
    return;
  }
  $("#metric-reward").textContent = fmtISK(plan.summary.total_reward_isk);
  const selected = plan.summary.selected_contract_ids?.length || 0;
  $("#metric-selected").textContent = `${selected} optional contract${selected === 1 ? "" : "s"} selected`;
  $("#metric-duration").textContent = fmtDuration(plan.summary.finish_seconds);
  const contractEvents = plan.route?.length || 0;
  const travelLegs = plan.travel_legs?.length || 0;
  $("#metric-route").textContent = `${contractEvents} contract events · ${travelLegs} travel legs`;
}

/** @param {Execution | null} execution */
function renderExecutionLock(execution) {
  const banner = $("#execution-lock-banner");
  const topPill = $("#execution-top-pill");
  const endButton = $("#end-execution-banner");
  if (!execution) {
    banner.classList.add("hidden");
    topPill.classList.add("hidden");
    endButton.classList.add("hidden");
    return;
  }

  const activeCount = Number(execution.active_count || 0);
  const safeToEnd = Boolean(execution.can_end_safely);
  const currentSystem = execution.current_system_name || execution.current_system_id || "unknown system";
  const deadline = execution.session_deadline ? new Date(execution.session_deadline) : null;
  const expired = deadline instanceof Date && Number.isFinite(deadline.getTime()) && deadline.getTime() < Date.now();

  banner.classList.remove("hidden");
  topPill.classList.remove("hidden");
  endButton.classList.toggle("hidden", !safeToEnd);
  $("#execution-top-pill-text").textContent = safeToEnd
    ? "Execution open · safe to end"
    : `Live route · ${activeCount} committed`;

  if (safeToEnd) {
    $("#execution-lock-title").textContent = "The previous execution session is still open";
    $("#execution-lock-detail").textContent = "No accepted courier commitments remain. End execution to unlock a fresh Scan, Rank and Solve, or resume the route if you still need its waypoints.";
  } else if (expired) {
    $("#execution-lock-title").textContent = "The saved route is past its planning horizon";
    $("#execution-lock-detail").textContent = `${activeCount} accepted courier commitment${activeCount === 1 ? " is" : "s are"} still protected at ${currentSystem}. The optimizer will not forget them automatically; record real progress or deliberately reset the live session.`;
  } else {
    $("#execution-lock-title").textContent = "A courier route is still in progress";
    $("#execution-lock-detail").textContent = `${activeCount} accepted courier commitment${activeCount === 1 ? " is" : "s are"} protected at ${currentSystem}. Scan, Rank and Solve stay locked so a restart cannot silently discard them; use Refresh market & replan for new opportunities.`;
  }
}

/** @param {Plan | null} plan @param {Execution | null} execution @param {boolean} pendingArm */
export function renderTrip(plan, execution, pendingArm) {
  renderPlanSummary(plan);
  renderProof(plan);
  renderRoute(plan, execution, pendingArm);
  renderCommitments(execution);
  const card = $("#execution-card");
  const commit = $("#commit-box");
  const liveTools = $("#live-tools");
  card.classList.toggle("hidden", !execution && !plan);
  if (!execution) {
    $("#execution-state-pill").textContent = "Plan ready";
    $("#exec-system").textContent = "--";
    $("#exec-active").textContent = "0";
    $("#exec-cargo").textContent = "0 m³";
    $("#exec-collateral").textContent = "0 ISK";
    commit.classList.toggle("hidden", !plan);
    liveTools.classList.add("hidden");
  } else {
    commit.classList.toggle("hidden", !pendingArm);
    liveTools.classList.remove("hidden");
    $("#execution-state-pill").textContent = pendingArm
      ? "Replan review"
      : execution.can_end_safely
        ? "No accepted commitments"
        : "Execution active";
    $("#exec-system").textContent = execution.current_system_name || String(execution.current_system_id);
    $("#exec-active").textContent = fmtNumber(execution.active_count);
    $("#exec-cargo").textContent = `${fmtNumber(execution.cargo_in_use_m3, 3)} m³`;
    $("#exec-collateral").textContent = fmtISK(execution.collateral_locked_isk);
    const guidance = $("#execution-guidance");
    const resetButton = $("#reset-execution");
    if (pendingArm) {
      guidance.textContent = "This revised route and avoidance policy are a proposal until you apply them. Existing accepted commitments remain live and can still be recorded. If a proposed new contract is unavailable, refresh and replan again instead of arming it.";
    } else if (execution.can_end_safely) {
      guidance.textContent = "No accepted courier commitments remain. You may keep following or replanning this trip, or end execution to unlock a completely new scan and plan.";
    } else {
      guidance.textContent = "Accepted courier commitments are protected during replanning and cannot be silently dropped. Record real pickups and deliveries as they happen.";
    }
    if (execution.can_end_safely) {
      resetButton.textContent = "End execution & start new plan";
      resetButton.classList.remove("danger");
    } else {
      resetButton.textContent = "Reset live session (advanced)";
      resetButton.classList.add("danger");
    }
  }
  renderExecutionLock(execution);
  $("#start-execution").textContent = execution ? "Apply revised plan to execution" : "Arm this plan for execution";
  const locked = (plan?.model?.collateral_mode || execution?.collateral_mode) === "locked";
  $("#locked-confirm-row").classList.toggle("hidden", !locked);
}
