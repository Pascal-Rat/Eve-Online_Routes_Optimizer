import { $, fmtNumber, fmtISK, makeCell } from "./display.js";

/** @typedef {import("./contracts").PlanPayload} Plan */
/** @typedef {import("./contracts").ExecutionPayload} Execution */
/** @typedef {import("./contracts").TravelLegPayload} Leg */
/** @typedef {import("./contracts").RouteStepPayload} Step */

/** @param {string} text @param {string} className */
function label(text, className) {
  const node = document.createElement("span");
  node.className = className;
  node.textContent = text;
  return node;
}

/** @param {Leg} leg @param {Step | undefined} step */
function stopDetails(leg, step) {
  const extra = document.createElement("div");
  extra.className = "stop-details";
  const path = document.createElement("div");
  path.className = "path";
  for (const system of leg.jump_path_systems || []) {
    if (path.childElementCount) path.append(" → ");
    const sec = system.security_status === null ? "" : ` ${system.security_status.toFixed(2)}`;
    path.append(label((system.name || system.system_id) + sec, system.security_band || ""));
  }
  extra.append(path);
  if (step) {
    extra.append(label([
      step.title, `Station #${step.location_id}`,
      step.volume_m3 && `Parcel ${fmtNumber(step.volume_m3, 3)} m³`,
      step.reward_isk && `Reward ${fmtISK(step.reward_isk, false)}`,
      step.collateral_isk && `Collateral ${fmtISK(step.collateral_isk, false)}`,
      `Hold after stop ${fmtNumber(step.cargo_after_m3, 3)} m³`,
    ].filter(Boolean).join(" · "), "load"));
  }
  return extra;
}

/** @param {number} id @param {string} action */
function recordButton(id, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "row-action";
  button.dataset.action = action;
  button.dataset.contractId = String(id);
  button.textContent = `Record ${action}`;
  button.setAttribute("aria-label", `Record ${action} #${id}`);
  return button;
}

/** @param {number} id @param {string} name */
function markerButton(id, name) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "row-action";
  button.textContent = "Mark reached";
  button.dataset.systemId = String(id);
  button.setAttribute("aria-label", `Mark ${name} reached`);
  return button;
}

/** @param {Leg} leg */
function jumpSummary(leg) {
  const count = leg.jump_count ?? Math.max(0, leg.jump_path.length - 1);
  const jumps = label(`${count} jump${count === 1 ? "" : "s"}`, "jumps");
  // Two highsec endpoints can hide a dangerous crossing between them.
  const bands = new Set(leg.jump_path_systems?.map(system => system.security_band));
  if (count && bands.has("null")) jumps.append(label("Nullsec", "null"));
  else if (count && bands.has("low")) jumps.append(label("Lowsec", "low"));
  return jumps;
}

/** @param {Leg} leg @param {Step | undefined} step @param {boolean} loop */
function stopRow(leg, step, loop) {
  const row = document.createElement("li");
  const stop = document.createElement("details");
  const summary = document.createElement("summary");
  const action = { pickup: "Pick up", delivery: "Deliver", waypoint: "Waypoint", finish: loop ? "Return" : "Finish" }[leg.kind];
  const destination = leg.to_system_name || String(leg.to_system_id);
  const target = label(destination, "system");
  const last = leg.jump_path_systems?.at(-1);
  if (last?.security_status != null) {
    target.append(label(last.security_status.toFixed(2), last.security_band || ""));
  }
  const task = label(action, "task " + leg.kind);
  if (step) task.append(label(`#${step.contract_id}`, "contract-id"));
  const value = step?.action === "delivery" && step.reward_isk !== undefined
    ? "+" + fmtISK(step.reward_isk)
    : step?.volume_m3 !== undefined ? `${fmtNumber(step.volume_m3, 3)} m³` : "";
  summary.append(
    label(String(leg.sequence).padStart(2, "0"), "stop-no"),
    target, task,
    jumpSummary(leg),
    label(value, step?.action === "delivery" ? "payout" : "volume"),
  );
  stop.append(summary, stopDetails(leg, step));
  row.append(stop);
  return row;
}

/** @param {Plan | null} plan @param {Execution | null} execution @param {boolean} reviewingPlan */
export function renderRoute(plan, execution, reviewingPlan) {
  const legs = plan?.travel_legs || [];
  const stops = $("#route-body");
  const fallback = $("#commitment-list");
  stops.replaceChildren();
  fallback.replaceChildren();

  const active = new Map(execution?.active_shipments.map(s => [s.contract.contract_id, s]));
  const completed = new Set(execution?.completed_contract_ids);
  const markers = new Map(execution?.remaining_required_systems.map(s => [s.system_id, s.name]));
  if (execution?.terminal_system_id && execution.current_system_id !== execution.terminal_system_id) {
    markers.set(execution.terminal_system_id, execution.terminal_system_name || String(execution.terminal_system_id));
  }
  // Waypoints and the final leg have no matching contract action.
  const steps = new Map(plan?.route.map(step => [`${step.contract_id}/${step.action}`, step]));
  const covered = new Set();
  for (const leg of legs) {
    if (leg.kind === "finish" && leg.from_system_id === leg.to_system_id) continue;
    const step = steps.get(`${leg.contract_id}/${leg.kind}`);
    const row = stopRow(leg, step, !!plan?.model.return_to_start);
    if (execution && step) {
      const id = step.contract_id;
      const shipment = active.get(id);
      const picked = step.action === "pickup" && shipment?.picked;
      if (completed.has(id) || picked) {
        row.className = "done";
        row.append(label("Done", "complete"));
      } else {
        const button = recordButton(id, step.action);
        if (!shipment && (reviewingPlan || !execution.pending_pickup_ids.includes(id))) {
          button.disabled = true;
          button.textContent = reviewingPlan ? "Await review" : "Replan required";
        } else if (step.action === "delivery" && !shipment?.picked) {
          button.disabled = true;
          button.textContent = "Await pickup";
        } else {
          covered.add(id);
          if (shipment) {
            row.querySelector("details")?.append(label(
              "Deliver by " + new Date(shipment.deadline).toLocaleString(), "deadline",
            ));
          }
        }
        row.append(button);
      }
    } else if (!step && markers.has(leg.to_system_id)) {
      row.append(markerButton(leg.to_system_id, markers.get(leg.to_system_id) || ""));
      markers.delete(leg.to_system_id);
    }
    stops.append(row);
  }

  // A failed replan or an extension can leave real commitments without a displayed route.
  for (const [id, shipment] of active) {
    if (covered.has(id)) continue;
    const target = shipment.picked ? shipment.destination_system_name : shipment.origin_system_name;
    const item = document.createElement("div");
    item.append(label(`#${id} · ${target} · Due ${new Date(shipment.deadline).toLocaleString()}`, "due"),
      recordButton(id, shipment.picked ? "delivery" : "pickup"));
    fallback.append(item);
  }
  for (const [id, name] of markers) {
    const button = markerButton(id, name);
    button.textContent = `Mark ${name} reached`;
    fallback.append(button);
  }
  $("#obligations").classList.toggle("hidden", !execution || (!!plan && !fallback.childElementCount));
  return stops.childElementCount > 0;
}

/** @param {import("./contracts").RankingPayload | null} payload */
export function renderRank(payload) {
  $("#rank-card").classList.toggle("hidden", !payload);
  const items = payload?.items || [];
  $("#rank-empty").classList.toggle("hidden", items.length > 0);
  $("#rank-wrap").classList.toggle("hidden", items.length === 0);
  $("#rank-count").textContent = `${items.length} shown · ${fmtNumber(payload?.scope?.eligible_contracts || 0)} eligible`;
  const tbody = $("#rank-body");
  tbody.replaceChildren();
  for (const item of items) {
    const tr = document.createElement("tr");
    const contractTd = document.createElement("td");
    contractTd.className = "contract-cell";
    if (item.title) {
      const title = document.createElement("strong");
      title.textContent = item.title;
      title.title = item.title;
      contractTd.append(title);
    }
    contractTd.append(label(`#${item.contract_id}`, "contract-id"));
    tr.append(contractTd);
    tr.append(makeCell(`${item.origin} → ${item.destination}`));
    tr.append(makeCell(fmtISK(item.reward_isk), "reward-cell"));
    tr.append(makeCell(`${fmtNumber(item.volume_m3, 3)} m³`));
    tr.append(makeCell(fmtISK(item.collateral_isk)));
    tr.append(makeCell(fmtNumber(item.solo_jumps)));
    tr.append(makeCell(fmtISK(item.reward_per_hour_isk)));
    tr.append(makeCell(item.reward_to_collateral === null ? "--" : Number(item.reward_to_collateral).toFixed(4)));
    tbody.append(tr);
  }
}
