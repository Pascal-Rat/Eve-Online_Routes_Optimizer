import { $, fmtNumber, fmtDuration, showNotice } from "./display.js";
import { api, ApiError } from "./api.js";
import { decode } from "./contract_validation.js";
import { PlanningForm } from "./planner_form.js";
import { runJob, waitForJob, cancelJob } from "./jobs.js";
import { renderRank } from "./route_view.js";
import { renderSnapshot, renderTrip, updateSnapshotAge } from "./workspace_view.js";

/** @typedef {import('./contracts').PlanPayload} Plan */
/** @typedef {import('./contracts').ExecutionPayload} Execution */
/** @typedef {import('./contracts').SnapshotSummary} Snapshot */
/** @typedef {{revision: number, proposal_id: string | null}} Identity */
/** @type {{snapshot: Snapshot | null, plan: Plan | null, execution: Execution | null,
 * busy: boolean, revision: number | null, proposalId: string | null,
 * readonly canApplyPlan: boolean, readonly reviewingPlan: boolean}} */
const state = {
  snapshot: null,
  plan: null,
  execution: null,
  busy: false,
  revision: null,
  proposalId: null,
  get canApplyPlan() { return Boolean(this.proposalId && this.plan?.certificate?.feasibility_verified); },
  get reviewingPlan() { return this.canApplyPlan && Boolean(this.execution); },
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
  $("#notice").classList.add("hidden");
  setBusy(true, title, detail);
  const started = performance.now();
  const elapsed = () => {
    const seconds = (performance.now() - started) / 1000;
    $("#busy-elapsed").textContent = `${fmtDuration(seconds)} elapsed`;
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
  $("#start-execution").disabled = state.busy || !state.canApplyPlan;
  const hasSnapshot = Boolean(state.snapshot);
  const live = Boolean(state.execution);
  $("#scan-button").disabled = state.busy || live;
  $("#rank-button").disabled = !hasSnapshot || state.busy || live;
  $("#solve-button").disabled = !hasSnapshot || state.busy || live;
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
  renderTrip(plan, execution, state.canApplyPlan);
  if (execution) renderRank(null);
  updateButtons();
}

async function extendHorizon() {
  const result = await withBusy("Adding flight time…", "Preserving every contract deadline.",
    () => mutate("/api/execution/extend", { minutes: $("#extend-minutes").value }));
  if (!result) return;
  setTrip(null, result.execution);
  showNotice("success", "Flight time extended.", "Deadlines stay fixed. Replan to update the route.");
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
    if (!payload.execution && payload.job?.operation === "rank" && payload.job.status === "completed") {
      renderRank(decode(payload.job.result, "RankResponse"));
    }
    if (payload.warnings?.length) {
      showNotice("warning", "Saved proposal needs attention.", payload.warnings.join(" "));
    } else if (payload.snapshot_requires_refresh) {
      showNotice("warning", "Map updated.", "Refresh contracts before planning.");
    } else if (state.reviewingPlan) {
      reviewNewRoute();
    } else if (!state.execution && state.plan?.certificate.feasibility_verified && !state.canApplyPlan) {
      showNotice("info", "Saved route.", "Use Find route again before starting this trip.");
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
    body.include_threat_intel ? "Checking listings and gate reports." : "Checking listings in the selected regions.",
    () => runJob("scan", body, "ScanResponse", state.revision),
  );
  if (!result?.snapshot) return;
  setSnapshot(result.snapshot);
  setTrip(null, null);
  renderRank(null);
  if (body.include_threat_intel && (!result.snapshot.threat_intel_fetched_at ||
      result.snapshot.threat_incomplete_region_ids.length)) {
    showNotice("warning", "Gate reports incomplete.", "Some recent losses may be missing.");
  }
}

async function rank() {
  const result = await withBusy(
    "Comparing jobs…", "Checking solo rewards per hour.",
    () => runJob("rank", form.plannerPayload(), "RankResponse", state.revision),
  );
  if (!result) return;
  renderRank(result);
  if (!result.scope.scope_untruncated) showNotice("warning", "Job limit active.", "Some contracts were skipped.");
  $("#rank-card").scrollIntoView({ block: "nearest" });
}

async function solve() {
  const result = await withBusy(
    "Finding a route…", "Checking cargo, collateral and flight time.",
    () => runJob("solve", form.plannerPayload(), "PlanResponse", state.revision),
  );
  if (!result) return;
  renderRank(null);
  setTrip(result.plan, result.execution);
  $("#route-card").scrollIntoView({ block: "nearest" });
}

async function startExecution() {
  const locked = (state.plan?.model?.collateral_mode || state.execution?.collateral_mode) === "locked";
  const selected = state.plan?.summary?.selected_contract_ids?.length || 0;
  if (locked && selected > 0 && !$("#locked-confirm").checked) {
    showNotice("warning", "Acceptance confirmation required.", "Check the box only after accepting every selected contract in EVE.");
    return;
  }
  const result = await withBusy(
    "Saving trip…", "Keeping accepted contracts for replanning.",
    () => mutate("/api/execution/start", { proposal_id: state.proposalId, confirm_locked_acceptance: locked && selected > 0 && $("#locked-confirm").checked }),
  );
  if (!result) return;
  setTrip(result.plan ?? null, result.execution);
  $("#workspace").scrollIntoView({ block: "start" });
}

/** @param {HTMLButtonElement} button */
async function recordStop(button) {
  const { action, contractId, systemId } = button.dataset;
  const progress = contractId ? { action, contract_id: contractId } : { action: "route_system", system_id: systemId };
  const reviewing = Boolean(state.proposalId);
  const result = await withBusy(
    "Saving progress…", button.textContent || "",
    () => mutate("/api/action", { ...progress, at: "now" }),
  );
  if (!result) return;
  setTrip(result.plan ?? null, result.execution);
  if (reviewing) {
    await loadStatus();
    showNotice("warning", "Trip updated.", "Replan again before applying a new route.");
  }
}

async function replan() {
  const result = await withBusy(
    "Updating route…",
    "Keeping accepted jobs and checking new listings.",
    () => runJob("replan", { ...form.plannerPayload(), refresh: true }, "PlanResponse", state.revision),
  );
  if (!result) return;
  setSnapshot(result.snapshot);
  form.hydratePlannerFromPlan(result.plan);
  setTrip(result.plan, result.execution);
  if (state.reviewingPlan) reviewNewRoute();
}

function reviewNewRoute() {
  showNotice("warning", "Review the new route.", "Your current trip stays active until you apply the changes.");
}

async function resetExecution() {
  const canEndSafely = Boolean(state.execution?.can_end_safely);
  const question = canEndSafely
    ? "End this trip and plan another?"
    : "Forget this trip and its accepted contracts in the planner? You still owe those deliveries in EVE.";
  if (!window.confirm(question)) return;
  const result = await withBusy(
    canEndSafely ? "Ending trip…" : "Forgetting trip…",
    "Keeping your last scan.",
    () => mutate("/api/execution/reset", {}),
  );
  if (!result) return;
  setTrip(null, null);
  if (!canEndSafely) showNotice("warning", "Tracking stopped.", "Check your accepted jobs in EVE.");
}

// Trip edits invalidate the displayed proposal. A flight already in progress keeps its rules.
function clearPreview() {
  if (state.execution) return;
  if (state.plan) setTrip(null, null);
  renderRank(null);
}

function wireEvents() {
  $("#planner-form").addEventListener("input", clearPreview);
  $("#planner-form").addEventListener("click", event => {
    if (event.target instanceof Element && event.target.closest("#reset-defaults, .selection-chip button")) {
      clearPreview();
    }
  }, true);
  $("#guide-button").addEventListener("click", () => $("#guide").showModal());
  $("#dismiss").addEventListener("click", () => $("#notice").classList.add("hidden"));
  $("#close-rank").addEventListener("click", () => renderRank(null));
  $("#cancel-job").addEventListener("click", cancelJob);
  $("#extend-horizon").addEventListener("click", extendHorizon);
  $("#scan-button").addEventListener("click", scan);
  $("#rank-button").addEventListener("click", rank);
  $("#solve-button").addEventListener("click", solve);
  $("#start-execution").addEventListener("click", startExecution);
  $("#replan-button").addEventListener("click", replan);
  $("#reset-execution").addEventListener("click", resetExecution);
  document.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest("button.row-action");
    if (!(button instanceof HTMLButtonElement) || button.disabled) return;
    recordStop(button);
  });
}

wireEvents();
loadStatus();
window.setInterval(() => updateSnapshotAge(state.snapshot), 1000);
