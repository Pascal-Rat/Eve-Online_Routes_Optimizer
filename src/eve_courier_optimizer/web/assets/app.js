import { $, fmtNumber, fmtISK, fmtDuration, showNotice } from "./display.js";
import { api, ApiError } from "./api.js";
import { decode } from "./contract_validation.js";
import { PlanningForm } from "./planner_form.js";
import { runJob, waitForJob, cancelJob } from "./jobs.js";
import { renderRank } from "./route_view.js";
import { renderSnapshot, renderTrip, updateSnapshotAge, setWorkflow } from "./workspace_view.js";

/** @typedef {import('./contracts').PlanPayload} Plan */
/** @typedef {import('./contracts').ExecutionPayload} Execution */
/** @typedef {import('./contracts').SnapshotSummary} Snapshot */
/** @typedef {{revision: number, proposal_id: string | null}} Identity */
/** @type {{snapshot: Snapshot | null, plan: Plan | null, execution: Execution | null,
 * busy: boolean, revision: number | null, proposalId: string | null,
 * readonly canArm: boolean, readonly pendingArm: boolean}} */
const state = {
  snapshot: null,
  plan: null,
  execution: null,
  busy: false,
  revision: null,
  proposalId: null,
  get canArm() { return Boolean(this.proposalId && this.plan?.certificate?.feasibility_verified); },
  get pendingArm() { return this.canArm && Boolean(this.execution); },
};

const form = new PlanningForm();

/** @param {Identity} payload */
function rememberRevision(payload) {
  if (!Number.isSafeInteger(payload.revision)) throw new Error("The server returned an invalid workspace revision.");
  state.revision = payload.revision;
  state.proposalId = payload.proposal_id ?? null;
}

/** @param {string} path @param {object} body */
function mutate(path, body) {
  return api(path, "ExecutionResponse", { body: { ...body, expected_revision: state.revision } });
}

/** @param {boolean} active @param {string} [title] @param {string} [detail] */
function setBusy(active, title = "Working…", detail = "") {
  state.busy = active;
  $("#busy-title").textContent = title;
  $("#busy-detail").textContent = detail;
  $("#busy-layer").classList.toggle("hidden", !active);
  $("#workspace").inert = active;
  updateButtons();
}

/** @template {Identity} T @param {string} title @param {string} detail
 * @param {() => Promise<T | null>} action @returns {Promise<T | null | undefined>} */
async function withBusy(title, detail, action) {
  if (state.busy) return;
  setBusy(true, title, detail);
  const started = performance.now();
  const elapsed = () => {
    const seconds = (performance.now() - started) / 1000;
    $("#busy-elapsed").textContent = `Elapsed ${fmtDuration(seconds)} · you can return to this page while it runs`;
  };
  elapsed();
  const timer = setInterval(elapsed, 1000);
  try {
    const result = await action();
    if (result && Object.hasOwn(result, "revision")) rememberRevision(result);
    return result;
  } catch (error) {
    showNotice("error", "Action failed.", error instanceof Error ? error.message : String(error));
    return null;
  } finally {
    clearInterval(timer);
    $("#busy-elapsed").textContent = "";
    setBusy(false);
  }
}

function updateButtons() {
  $("#start-execution").disabled = state.busy || !state.canArm;
  const hasSnapshot = Boolean(state.snapshot);
  const live = Boolean(state.execution);
  $("#scan-button").disabled = state.busy || live;
  $("#rank-button").disabled = !hasSnapshot || state.busy || live;
  $("#solve-button").disabled = !hasSnapshot || state.busy || live;
  const lockHint = "Planning is locked while an execution session is active. Resume the current route, refresh and replan, or end the execution session first.";
  for (const selector of ["#scan-button", "#rank-button", "#solve-button"]) {
    const button = $(selector);
    if (live) {
      button.title = lockHint;
      button.setAttribute("aria-describedby", "execution-lock-detail");
    } else {
      if (button.title === lockHint) button.removeAttribute("title");
      button.removeAttribute("aria-describedby");
    }
  }
  $("#download-plan").classList.toggle("disabled", !state.plan);
}

/** @param {Snapshot | null} snapshot */
function setSnapshot(snapshot) {
  state.snapshot = snapshot;
  form.snapshot = snapshot;
  form.updateRiskStatus();
  renderSnapshot(snapshot);
}

/** @param {Plan | null} plan @param {Execution | null} execution */
function setTrip(plan, execution) {
  if (state.plan !== plan) $("#locked-confirm").checked = false;
  state.plan = plan;
  state.execution = execution;
  renderTrip(plan, execution, state.pendingArm);
  setWorkflow(execution ? "run" : plan ? "solve" : state.snapshot ? "rank" : "scan");
  updateButtons();
}

async function extendHorizon() {
  const result = await withBusy("Extending planning horizon…", "Preserving every contract deadline.",
    () => mutate("/api/execution/extend", { minutes: $("#extend-minutes").value }));
  if (!result) return;
  setTrip(null, result.execution);
  showNotice("success", "Planning horizon extended.", "Accepted contracts and their deadlines are unchanged. Replan to compute a new route.");
}

/** @returns {Promise<void>} */
async function loadStatus() {
  try {
    const payload = await api("/api/status", "StatusWithJob");
    const runningJob = payload.job;
    if (runningJob?.status === "running") {
      await withBusy("Resuming background operation…", runningJob.progress,
        () => waitForJob(runningJob));
      return loadStatus();
    }
    rememberRevision(payload);
    if (!payload.sde || !Number.isSafeInteger(payload.sde.build_number)) {
      throw new Error("The server returned an invalid workspace status.");
    }
    $("#sde-pill").textContent = `SDE ${payload.sde.build_number} · ${fmtNumber(payload.sde.systems)} systems`;
    setSnapshot(payload.snapshot);
    form.hydratePlannerFromPlan(payload.plan);
    setTrip(payload.plan, payload.execution);
    if (payload.job?.operation === "rank" && payload.job.status === "completed") {
      renderRank(decode(payload.job.result, "RankResponse"));
    }
    if (payload.warnings?.length) {
      showNotice("warning", "Saved proposal needs attention.", payload.warnings.join(" "));
    } else if (payload.execution) {
      showNotice("warning", "Live execution restored.", "This route survived the restart. Planning controls remain locked until you end the session; use the persistent banner above to resume it.");
    } else if (payload.snapshot) {
      showNotice("info", "Snapshot restored.", "You can inspect or solve it immediately, or scan again for a fresh market observation.");
    }
  } catch (error) {
    if (error instanceof ApiError && error.kind === "network") {
      showNotice("warning", "Local backend not connected.", "Start `eve-courier web` and refresh this page.");
      $("#sde-pill").textContent = "Backend offline";
    } else {
      const message = error instanceof Error ? error.message : String(error);
      showNotice("error", error instanceof ApiError ? "Could not load the workspace." : "Could not display the workspace.", message);
      $("#sde-pill").textContent = "Workspace unavailable";
      console.error("Workspace restoration failed", error);
    }
  }
}

async function scan() {
  if (form.regionScope === "selected" && !form.selectedRegions.length) {
    showNotice("error", "Region required.", "Search and add at least one region, or choose a region preset.");
    return;
  }
  /** @type {Record<string, unknown>} */
  const body = form.regionScope === "selected"
    ? { region_scope: "selected", regions: form.selectedRegions.map((item) => item.id || item.name) }
    : { region_scope: form.regionScope };
  if (form.regionScope === "security" || form.regionScope === "empire") {
    body.security_bands = form.plannerPayload().security_bands;
  }
  body.include_threat_intel = $("#gank-awareness").checked;
  body.threat_window_hours = $("#threat-window-hours").value;
  body.threat_gate_radius_km = $("#threat-gate-radius-km").value;
  if (body.include_threat_intel) {
    const planning = form.plannerPayload();
    body.threat_scope_to_plan = true;
    body.start = planning.start;
    body.duration_hours = planning.duration_hours;
    body.duration_minutes = planning.duration_minutes;
    body.security_bands = planning.security_bands;
    body.seconds_per_jump = planning.seconds_per_jump;
  }
  const result = await withBusy(
    "Scanning public courier contracts…",
    form.regionScope === "all"
      ? "Scanning all contract regions with bounded ESI concurrency; gate intel is limited to the proof-safe reachable route envelope."
      : form.regionScope === "security"
        ? "Skipping SDE regions that contain no system in the selected security bands; mixed regions are retained."
        : "Using bounded ESI concurrency and cache/rate-limit handling; gate intel covers every region this configured route could traverse.",
    () => runJob("scan", body, "ScanResponse", state.revision),
  );
  if (!result?.snapshot) return;
  setSnapshot(result.snapshot);
  setTrip(null, null);
  renderRank(null);
  const riskRequested = $("#gank-awareness").checked;
  const riskReady = Boolean(result.snapshot.threat_intel_fetched_at);
  const incompleteRegions = result.snapshot.threat_incomplete_region_ids?.length || 0;
  const riskComplete = riskReady && incompleteRegions === 0;
  const scope = result.snapshot.region_names.length > 4
    ? `${result.snapshot.region_names.length} regions`
    : result.snapshot.region_names.join(", ");
  showNotice(
    !riskRequested || riskComplete ? "success" : "warning",
    "Snapshot captured.",
    `${fmtNumber(result.snapshot.contracts)} public couriers observed across ${scope}. ${riskReady ? `${fmtNumber(result.snapshot.gate_threat_events)} gate-relevant zKill events captured${incompleteRegions ? `; ${incompleteRegions} region observations are incomplete` : ""}.` : riskRequested ? "Gate intel is unavailable; normal solving still works." : "Gate intel was not requested."}`,
  );
}

async function rank() {
  const result = await withBusy(
    "Ranking feasible opportunities…",
    "Applying endpoint, security, danger-policy, capacity, collateral, expiry and horizon filters.",
    () => runJob("rank", form.plannerPayload(), "RankResponse", state.revision),
  );
  if (!result) return;
  renderRank(result);
  setWorkflow("rank");
  const truncated = !result.scope.scope_untruncated;
  showNotice(
    truncated ? "warning" : "success",
    `${fmtNumber(result.scope.eligible_contracts)} contracts are individually eligible.`,
    truncated ? "A heuristic candidate cap is active, so any subsequent optimality proof has a truncated scope." : "No heuristic candidate truncation is active.",
  );
}

async function solve() {
  const cap = $("#max-candidates").value.trim();
  const result = await withBusy(
    "Optimizing route & proving reward…",
    cap ? "Exact inside the retained candidate set. The certificate will mark the global scope as truncated." : "No candidate cap: the solver is working over every eligible contract retained by safe reductions.",
    () => runJob("solve", form.plannerPayload(), "PlanResponse", state.revision),
  );
  if (!result) return;
  setTrip(result.plan, result.execution);
  const cert = result.plan.certificate;
  const global = cert.status === "proven_optimal" && cert.scope_untruncated;
  showNotice(
    global ? "success" : "warning",
    global ? "Global optimum proven for this model and snapshot." : "Route solved; read the certificate scope.",
    global ? `Reward ${fmtISK(result.plan.summary.total_reward_isk)} matches the solver's best bound.` : cert.claim,
  );
}

async function startExecution() {
  const locked = (state.plan?.model?.collateral_mode || state.execution?.collateral_mode) === "locked";
  const selected = state.plan?.summary?.selected_contract_ids?.length || 0;
  if (locked && selected > 0 && !$("#locked-confirm").checked) {
    showNotice("warning", "Acceptance confirmation required.", "Check the box only after accepting every selected contract in EVE.");
    return;
  }
  const result = await withBusy(
    "Arming execution state…",
    "Persisting accepted commitments so replanning cannot silently drop them.",
    () => mutate("/api/execution/start", { proposal_id: state.proposalId, confirm_locked_acceptance: locked && selected > 0 && $("#locked-confirm").checked }),
  );
  if (!result) return;
  setTrip(state.plan, result.execution);
  showNotice("success", "Execution session armed.", "Use the route-table buttons to record real pickups and deliveries.");
}

/** @param {string | undefined} action @param {string} contractId */
async function recordAction(action, contractId) {
  if (!action || !contractId) return;
  const invalidatesReview = state.pendingArm;
  const result = await withBusy(
    `Recording ${action}…`,
    `Contract #${contractId}; the transition is validated before persistent state is changed.`,
    () => mutate("/api/action", { action, contract_id: contractId, at: "now" }),
  );
  if (!result) return;
  setTrip(state.plan, result.execution);
  if (invalidatesReview) {
    showNotice(
      "warning",
      `${action === "pickup" ? "Pickup" : "Delivery"} recorded; proposal expired.`,
      `Contract #${contractId} changed the live state, so the unarmed revised plan is no longer armable. Refresh and replan again from the new facts.`,
    );
  } else {
    showNotice("success", `${action === "pickup" ? "Pickup" : "Delivery"} recorded.`, `Contract #${contractId} is reflected in the live execution state.`);
  }
}

/** @param {string} systemId @param {string | undefined} systemName */
async function recordRouteSystem(systemId, systemName) {
  const invalidatesReview = state.pendingArm;
  const result = await withBusy(
    "Recording route progress…",
    `${systemName} is being marked as reached in the persisted execution state.`,
    () => mutate("/api/action", { action: "route_system", system_id: systemId, at: "now" }),
  );
  if (!result) return;
  setTrip(state.plan, result.execution);
  showNotice(
    invalidatesReview ? "warning" : "success",
    invalidatesReview ? "Route progress recorded; proposal expired." : "Route progress recorded.",
    invalidatesReview
      ? `${systemName} is now satisfied, and the unarmed revised plan must be recomputed from this new state.`
      : `${systemName} is now satisfied for this trip.`,
  );
}

async function replan() {
  const result = await withBusy(
    "Refreshing market & replanning…",
    "Accepted contracts remain mandatory; fresh public opportunities may be added around them.",
    () => runJob("replan", { ...form.plannerPayload(), refresh: true }, "PlanResponse", state.revision),
  );
  if (!result) return;
  setSnapshot(result.snapshot);
  form.hydratePlannerFromPlan(result.plan);
  setTrip(result.plan, result.execution);
  if (result.plan.certificate?.status === "proven_infeasible") {
    if ((result.execution?.active_count || 0) > 0) {
      showNotice(
        "error",
        "Remaining trip is proven infeasible.",
        "The accepted commitments cannot all fit the remaining time and route policy. The execution session is still usable: record actual progress and replan again, or reset only if you deliberately want to stop preserving those commitments.",
      );
    } else {
      showNotice(
        "warning",
        "This trip is proven infeasible.",
        "No accepted courier commitments remain, so you can safely end execution and start a fresh plan with different route or time constraints.",
      );
    }
    return;
  }
  if (state.pendingArm) {
    showNotice("warning", "Replan is ready but not armed yet.", "Review the new certificate and route. In locked mode, accept any newly selected contracts in EVE before applying the revised plan.");
  } else if (state.canArm) {
    showNotice("success", "Replan ready.", "Existing accepted shipments remain mandatory; future optional jobs become commitments only when you record their pickups.");
  }
}

async function resetExecution() {
  const canEndSafely = Boolean(state.execution?.can_end_safely);
  const question = canEndSafely
    ? "End this execution session and unlock a new scan and plan?"
    : "Reset the persisted live execution session? Accepted courier commitments are still recorded. Continue only if you deliberately want the optimizer to stop preserving them.";
  if (!window.confirm(question)) return;
  const result = await withBusy(
    canEndSafely ? "Ending execution session…" : "Resetting execution session…",
    "The snapshot remains available for a new plan. The saved execution and proposal will be cleared.",
    () => mutate("/api/execution/reset", {}),
  );
  if (!result) return;
  setTrip(null, null);
  if (canEndSafely) {
    showNotice("success", "Execution ended.", "Planning is unlocked. Scan fresh market data or solve again from the current snapshot.");
  } else {
    showNotice("warning", "Live session reset.", "The optimizer no longer treats previously recorded commitments as mandatory. Verify your in-game contracts before solving again.");
  }
}

function wireEvents() {
  $("#cancel-job").addEventListener("click", cancelJob);
  $("#extend-horizon").addEventListener("click", extendHorizon);
  $("#scan-button").addEventListener("click", scan);
  $("#rank-button").addEventListener("click", rank);
  $("#solve-button").addEventListener("click", solve);
  $("#start-execution").addEventListener("click", startExecution);
  $("#replan-button").addEventListener("click", replan);
  $("#reset-execution").addEventListener("click", resetExecution);
  $("#resume-execution").addEventListener("click", () => {
    $("#execution-card").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  $("#end-execution-banner").addEventListener("click", resetExecution);
  document.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest("button.row-action");
    if (!(button instanceof HTMLButtonElement) || button.disabled) return;
    if (button.dataset.contractId) recordAction(button.dataset.action, button.dataset.contractId);
    else if (button.dataset.systemId) recordRouteSystem(button.dataset.systemId, button.dataset.systemName);
  });
}

wireEvents();
loadStatus();
window.setInterval(() => updateSnapshotAge(state.snapshot), 1000);
