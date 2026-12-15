import { $, inputs, field, fmtNumber, fmtISK, showNotice } from "./display.js";
import { wireAutocomplete } from "./autocomplete.js";

/** @typedef {{id?: number, name: string}} Selection */
/** @typedef {"security" | "empire" | "all" | "selected"} RegionScope */
const defaults = {
  start: "Jita",
  "cargo-m3": "62500",
  "collateral-isk": "1",
  "collateral-unit": "b",
  "duration-hours": "3",
  "duration-minutes": "0",
  "collateral-mode": "locked",
  "max-simultaneous-contracts": "",
  "threat-min-events": "1",
  "threat-window-hours": "2",
  "threat-gate-radius-km": "250",
  "seconds-per-jump": "60",
  "service-seconds": "30",
  "time-limit": "60",
  workers: "4",
  "max-candidates": "",
};

/** @param {Selection} left @param {Selection} right */
function sameSelection(left, right) {
  if (left.id !== null && left.id !== undefined && right.id !== null && right.id !== undefined) {
    return String(left.id) === String(right.id);
  }
  return String(left.name).toLocaleLowerCase() === String(right.name).toLocaleLowerCase();
}

/** @param {Selection} item @param {() => void} onRemove */
function selectionChip(item, onRemove) {
  const chip = document.createElement("span");
  chip.className = "selection-chip";
  const name = document.createElement("span");
  name.textContent = item.name;
  const remove = document.createElement("button");
  remove.type = "button";
  remove.setAttribute("aria-label", `Remove ${item.name}`);
  remove.textContent = "×";
  remove.addEventListener("click", onRemove);
  chip.append(name, remove);
  return chip;
}

/** Keep decimal commas and grouped thousands consistent with parse_human_isk.
 * @param {string} text @param {string} unit */
export function collateralPreview(text, unit) {
  const hint = "Use a number such as 750M, 1.5B or 1,5B.";
  const match = text.trim().match(/^\+?([0-9.,_]+)\s*([kmb]?)\s*(?:isk)?$/i);
  if (!match) return hint;
  let digits = match[1];
  if (/^[0-9]*,[0-9]{1,2}$/.test(digits)) {
    digits = digits.replace(",", ".");
  } else if (/^[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?$/.test(digits)) {
    digits = digits.replaceAll(",", "");
  } else if (/^(?:[0-9]+(?:_[0-9]+)*(?:\.[0-9]*)?|\.[0-9]+)$/.test(digits)) {
    digits = digits.replaceAll("_", "");
  } else {
    return hint;
  }
  /** @type {Record<string, number>} */
  const multipliers = { isk: 1, k: 1e3, m: 1e6, b: 1e9 };
  const amount = Number(digits) * multipliers[match[2].toLowerCase() || unit];
  return Number.isFinite(amount) ? "Using " + fmtISK(amount, false) : "Collateral is too large to preview.";
}

export class PlanningForm {
  constructor() {
    /** @type {RegionScope} */
    this.regionScope = "security";
    /** @type {Selection[]} */
    this.selectedRegions = [];
    /** @type {Selection[]} */
    this.avoidedSystems = [];
    /** @type {Selection[]} */
    this.requiredSystems = [];
    /** @type {import("./contracts").SnapshotSummary | null} */
    this.snapshot = null;
    this.wireEvents();
  }

  plannerPayload() {
    const cap = $("#max-candidates").value.trim();
    const simultaneousCap = $("#max-simultaneous-contracts").value.trim();
    const startId = $("#start").dataset.systemId;
    const finishInput = $("#finish-system");
    const finish = $("#return-to-start").checked
      ? null
      : (finishInput.dataset.systemId || finishInput.value.trim() || null);
    return {
      start: startId || $("#start").value.trim(),
      cargo_m3: $("#cargo-m3").value,
      collateral_isk: $("#collateral-isk").value,
      collateral_unit: $("#collateral-unit").value,
      duration_hours: $("#duration-hours").value,
      duration_minutes: $("#duration-minutes").value,
      security_bands: inputs('input[name="security-band"]:checked').map((input) => input.value),
      collateral_mode: $("#collateral-mode").value,
      avoid_systems: this.avoidedSystems.map((item) => item.id || item.name),
      required_systems: this.requiredSystems.map((item) => item.id || item.name),
      return_to_start: $("#return-to-start").checked,
      finish_system: finish,
      max_simultaneous_contracts: simultaneousCap === "" ? null : simultaneousCap,
      gank_awareness: $("#gank-awareness").checked,
      threat_categories: inputs('input[name="threat-category"]:checked').map((input) => input.value),
      threat_min_events: $("#threat-min-events").value,
      seconds_per_jump: $("#seconds-per-jump").value,
      service_seconds: $("#service-seconds").value,
      time_limit: $("#time-limit").value,
      workers: $("#workers").value,
      max_candidates: cap === "" ? null : cap,
    };
  }

  /** @param {import("./contracts").PlanPayload | null} plan */
  hydratePlannerFromPlan(plan) {
    const model = plan?.model;
    if (!model) return;

    const start = $("#start");
    if (model.start_system_id !== null && model.start_system_id !== undefined) {
      start.value = model.start_system_name || String(model.start_system_id);
      start.dataset.systemId = String(model.start_system_id);
    }
    if (model.cargo_capacity_m3 !== null && model.cargo_capacity_m3 !== undefined) {
      $("#cargo-m3").value = String(model.cargo_capacity_m3);
    }

    const collateralText = String(model.collateral_budget_isk ?? "");
    let collateralValue = collateralText;
    let collateralUnit = "isk";
    if (/^\d+$/.test(collateralText)) {
      const amount = BigInt(collateralText);
      for (const [unit, factor] of /** @type {[string, bigint][]} */ ([["b", 1_000_000_000n], ["m", 1_000_000n], ["k", 1_000n]])) {
        if (amount >= factor && amount % factor === 0n) {
          collateralValue = String(amount / factor);
          collateralUnit = unit;
          break;
        }
      }
    }
    $("#collateral-isk").value = collateralValue;
    $("#collateral-unit").value = collateralUnit;

    const horizonSeconds = Number(model.horizon_seconds || 0);
    $("#duration-hours").value = String(Math.floor(horizonSeconds / 3600));
    $("#duration-minutes").value = String(Math.floor((horizonSeconds % 3600) / 60));
    if (model.collateral_mode) $("#collateral-mode").value = String(model.collateral_mode);
    $("#max-simultaneous-contracts").value = model.max_simultaneous_contracts === null
      || model.max_simultaneous_contracts === undefined
      ? ""
      : String(model.max_simultaneous_contracts);

    const allowedBands = new Set(model.allowed_security_bands || []);
    inputs('input[name="security-band"]').forEach((input) => {
      input.checked = allowedBands.has(input.value);
    });
    this.avoidedSystems = (model.avoided_systems || []).map((system) => ({
      id: system.id,
      name: system.name,
    }));
    this.requiredSystems = (model.required_systems || []).map((system) => ({
      id: system.id,
      name: system.name,
    }));

    $("#return-to-start").checked = Boolean(model.return_to_start);
    const finish = $("#finish-system");
    if (model.finish_system_id !== null && model.finish_system_id !== undefined) {
      finish.value = model.finish_system_name || String(model.finish_system_id);
      finish.dataset.systemId = String(model.finish_system_id);
    } else {
      finish.value = "";
      delete finish.dataset.systemId;
    }

    const threatCategories = new Set(model.threat_categories || []);
    const threatEnabled = threatCategories.size > 0;
    $("#gank-awareness").checked = threatEnabled;
    inputs('input[name="threat-category"]').forEach((input) => {
      input.checked = threatEnabled ? threatCategories.has(input.value) : input.value !== "any_gate_pvp";
    });
    $("#gank-settings").classList.toggle("hidden", !threatEnabled);
    if (model.threat_min_events !== null && model.threat_min_events !== undefined) {
      $("#threat-min-events").value = String(model.threat_min_events);
    }
    if (model.threat_window_seconds) {
      $("#threat-window-hours").value = String(Number(model.threat_window_seconds) / 3600);
    }
    if (model.threat_gate_radius_m !== null && model.threat_gate_radius_m !== undefined) {
      $("#threat-gate-radius-km").value = String(Number(model.threat_gate_radius_m) / 1000);
    }
    if (model.seconds_per_jump) $("#seconds-per-jump").value = String(model.seconds_per_jump);
    if (model.service_seconds !== null && model.service_seconds !== undefined) {
      $("#service-seconds").value = String(model.service_seconds);
    }

    this.renderRegionPicker();
    this.renderAvoidPicker();
    this.renderRequiredPicker();
    this.updateRouteShapeControls();
    this.updateCollateralPreview();
    this.updateRiskStatus();
  }

  renderRegionPicker() {
    const custom = this.regionScope === "selected";
    $("#region-field").classList.toggle("hidden", !custom);
    $("#region-search").disabled = !custom;
    const presets = {
      security: $("#security-regions"),
      empire: $("#empire-regions"),
      all: $("#all-regions"),
      selected: $("#custom-regions"),
    };
    for (const [scope, button] of Object.entries(presets)) {
      button.setAttribute("aria-pressed", String(this.regionScope === scope));
    }
    $("#region-chips").replaceChildren(...this.selectedRegions.map((item) => selectionChip(item, () => {
      this.selectedRegions = this.selectedRegions.filter((candidate) => !sameSelection(candidate, item));
      this.renderRegionPicker();
    })));
    $("#region-scope-help").textContent = {
      security: "Scan regions that contain your allowed space.",
      empire: "Scan NPC Empire regions within your security limits.",
      all: "Scan every region. This can take longer.",
      selected: "",
    }[this.regionScope];
  }

  updateFilterCount() {
    const count = this.avoidedSystems.length + this.requiredSystems.length + Number($("#gank-awareness").checked);
    $("#filter-count").textContent = count ? String(count) : "";
  }

  renderAvoidPicker() {
    this.updateFilterCount();
    const chips = $("#avoid-chips");
    chips.replaceChildren(...this.avoidedSystems.map((item) => selectionChip(item, () => {
      this.avoidedSystems = this.avoidedSystems.filter((candidate) => !sameSelection(candidate, item));
      this.renderAvoidPicker();
    })));
  }

  renderRequiredPicker() {
    this.updateFilterCount();
    const chips = $("#required-chips");
    chips.replaceChildren(...this.requiredSystems.map((item) => selectionChip(item, () => {
      this.requiredSystems = this.requiredSystems.filter(
        (candidate) => !sameSelection(candidate, item),
      );
      this.renderRequiredPicker();
    })));
  }

  updateRouteShapeControls() {
    const loop = $("#return-to-start").checked;
    $("#finish-system").disabled = loop;
    $("#finish-system-field").classList.toggle("hidden", loop);
    $("#rolling-warning").classList.toggle("hidden", $("#collateral-mode").value !== "rolling");
  }

  updateCollateralPreview() {
    $("#collateral-preview").textContent = collateralPreview(
      $("#collateral-isk").value, $("#collateral-unit").value,
    );
  }

  updateRiskStatus() {
    const node = $("#risk-data-status");
    node.classList.remove("ready", "unavailable");
    if (!this.snapshot) {
      node.textContent = "Scan to check recent reports. Coverage can be incomplete.";
      return;
    }
    if (!this.snapshot.threat_intel_fetched_at) {
      node.classList.add("unavailable");
      node.textContent = "Rescan to include gate reports.";
      return;
    }
    const incomplete = this.snapshot.threat_incomplete_region_ids?.length || 0;
    node.classList.add(incomplete ? "unavailable" : "ready");
    node.textContent = `${fmtNumber(this.snapshot.gate_threat_events)} gate reports${incomplete ? " · partial coverage" : ""}`;
  }

  wireSuggestions() {
    wireAutocomplete({
      input: $("#region-search"),
      menu: $("#region-options"),
      endpoint: "/api/regions",
      minChars: 0,
      onSelect: (item) => {
        if (!this.selectedRegions.some((candidate) => sameSelection(candidate, item))) {
          this.selectedRegions.push(item);
        }
        $("#region-search").value = "";
        this.renderRegionPicker();
      },
    });
    wireAutocomplete({
      input: $("#start"),
      menu: $("#start-options"),
      endpoint: "/api/systems",
      minChars: 2,
      onInput: () => { delete $("#start").dataset.systemId; },
      onSelect: (item) => {
        $("#start").value = item.name;
        $("#start").dataset.systemId = String(item.id);
      },
    });
    wireAutocomplete({
      input: $("#avoid-search"),
      menu: $("#avoid-options"),
      endpoint: "/api/systems",
      minChars: 2,
      onSelect: (item) => {
        if (!this.avoidedSystems.some((candidate) => sameSelection(candidate, item))) {
          this.avoidedSystems.push(item);
        }
        $("#avoid-search").value = "";
        this.renderAvoidPicker();
      },
    });
    wireAutocomplete({
      input: $("#required-search"),
      menu: $("#required-options"),
      endpoint: "/api/systems",
      minChars: 2,
      onSelect: (item) => {
        if (!this.requiredSystems.some((candidate) => sameSelection(candidate, item))) {
          this.requiredSystems.push(item);
        }
        $("#required-search").value = "";
        this.renderRequiredPicker();
      },
    });
    wireAutocomplete({
      input: $("#finish-system"),
      menu: $("#finish-options"),
      endpoint: "/api/systems",
      minChars: 2,
      onInput: () => { delete $("#finish-system").dataset.systemId; },
      onSelect: (item) => {
        $("#finish-system").value = item.name;
        $("#finish-system").dataset.systemId = String(item.id);
      },
    });
  }

  wireEvents() {
    $("#reset-defaults").addEventListener("click", () => {
      for (const [id, value] of Object.entries(defaults)) field(`#${id}`).value = value;
      delete $("#start").dataset.systemId;
      this.regionScope = "security";
      this.selectedRegions = [];
      this.avoidedSystems = [];
      this.requiredSystems = [];
      $("#return-to-start").checked = true;
      $("#finish-system").value = "";
      delete $("#finish-system").dataset.systemId;
      inputs('input[name="security-band"]').forEach((input) => { input.checked = input.value === "high"; });
      $("#gank-awareness").checked = false;
      inputs('input[name="threat-category"]').forEach((input) => {
        input.checked = input.value !== "any_gate_pvp";
      });
      $("#gank-settings").classList.add("hidden");
      $("#locked-confirm").checked = false;
      this.renderRegionPicker();
      this.renderAvoidPicker();
      this.renderRequiredPicker();
      this.updateRouteShapeControls();
      this.updateCollateralPreview();
      this.updateRiskStatus();
      showNotice("info", "Defaults restored.", "Your last scan is unchanged.");
    });
    /** @param {RegionScope} scope */
    const choose = (scope) => {
      this.regionScope = scope;
      this.renderRegionPicker();
      if (scope === "selected") $("#region-search").focus();
    };
    $("#security-regions").addEventListener("click", () => choose("security"));
    $("#empire-regions").addEventListener("click", () => choose("empire"));
    $("#all-regions").addEventListener("click", () => choose("all"));
    $("#custom-regions").addEventListener("click", () => choose("selected"));
    inputs('input[name="security-band"]').forEach((input) => {
      input.addEventListener("change", () => {
        if (!inputs('input[name="security-band"]:checked').length) {
          input.checked = true;
          showNotice("warning", "One security band is required.", "Select another band first.");
        }
        if (this.regionScope === "security") this.renderRegionPicker();
      });
    });
    $("#gank-awareness").addEventListener("change", () => {
      const enabled = $("#gank-awareness").checked;
      $("#gank-settings").classList.toggle("hidden", !enabled);
      this.updateRiskStatus();
      this.updateFilterCount();
    });
    inputs('input[name="threat-category"]').forEach((input) => {
      input.addEventListener("change", () => {
        if ($("#gank-awareness").checked && !inputs('input[name="threat-category"]:checked').length) {
          input.checked = true;
          showNotice("warning", "One threat category is required.", "Select another category first.");
        }
      });
    });
    $("#collateral-isk").addEventListener("input", () => this.updateCollateralPreview());
    $("#collateral-unit").addEventListener("change", () => this.updateCollateralPreview());
    $("#collateral-mode").addEventListener("change", () => this.updateRouteShapeControls());
    $("#return-to-start").addEventListener("change", () => this.updateRouteShapeControls());
    $("#max-candidates").addEventListener("input", () => {
      if ($("#max-candidates").value.trim()) {
        showNotice("warning", "Candidate cap enabled.", "Some jobs may be skipped, including a better combination.");
      }
    });
    $("#planner-form").addEventListener("submit", (event) => event.preventDefault());
    this.wireSuggestions();
    this.renderRegionPicker();
    this.renderAvoidPicker();
    this.renderRequiredPicker();
    this.updateRouteShapeControls();
    this.updateCollateralPreview();
    this.updateRiskStatus();
  }
}
