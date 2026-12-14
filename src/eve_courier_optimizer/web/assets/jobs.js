import { api } from "./api.js";
import { decode } from "./contract_validation.js";
import { $, showNotice } from "./display.js";

/** @typedef {import('./contracts').RunningJob | import('./contracts').CompletedJob | import('./contracts').FailedJob | import('./contracts').CancelledJob} Job */
/** @typedef {import('./contracts').ScanResponse | import('./contracts').PlanResponse | import('./contracts').RankResponse} OperationResult */

/** @type {string | null} */
let jobId = null;

/** @param {Job} job @returns {Promise<OperationResult | null>} */
export async function waitForJob(job) {
  jobId = job.id;
  $("#cancel-job").classList.remove("hidden");
  $("#cancel-job").disabled = false;
  try {
    while (job.status === "running") {
      $("#busy-detail").textContent = job.progress;
      await new Promise((resolve) => window.setTimeout(resolve, 300));
      job = (await api(`/api/jobs/${job.id}`, "JobEnvelope")).job;
    }
    if (job.status === "failed") throw new Error(job.error || "Background operation failed.");
    if (job.status === "cancelled") {
      showNotice("info", "Operation cancelled.", "The saved snapshot, plan and accepted commitments were preserved.");
      return null;
    }
    return job.result;
  } finally {
    jobId = null;
    $("#cancel-job").classList.add("hidden");
  }
}

/** @template {"ScanResponse" | "RankResponse" | "PlanResponse"} K
 * @param {"scan" | "rank" | "solve" | "replan"} operation @param {object} body @param {K} contract
 * @param {number | null} revision
 * @returns {Promise<import('./contracts').ContractTypes[K] | null>} */
export async function runJob(operation, body, contract, revision) {
  const response = await api("/api/jobs", "JobEnvelope", { body: { operation, input: { ...body, expected_revision: revision } } });
  const result = await waitForJob(response.job);
  return result === null ? null : decode(result, contract);
}

export async function cancelJob() {
  if (!jobId) return;
  $("#cancel-job").disabled = true;
  try {
    await api(`/api/jobs/${jobId}/cancel`, "JobEnvelope", { body: {} });
  } catch (error) {
    $("#cancel-job").disabled = false;
    $("#busy-detail").textContent = error instanceof Error ? error.message : String(error);
  }
}
