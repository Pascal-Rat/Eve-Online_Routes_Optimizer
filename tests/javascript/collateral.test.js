import assert from "node:assert/strict";
import test from "node:test";
import { collateralPreview } from "../../src/eve_courier_optimizer/web/assets/planner_form.js";

test("the collateral preview shows the full amount for both decimal separators", () => {
  for (const [text, unit, expected] of [
    ["1,5", "b", "1,500,000,000"], ["1.5B", "m", "1,500,000,000"],
    [",75B", "m", "750,000,000"], ["1,250M", "isk", "1,250,000,000"],
    ["1_000.5K", "b", "1,000,500"], ["1,000,000.50", "isk", "1,000,000.5"],
  ]) assert.equal(collateralPreview(text, unit), "Using " + expected + " ISK");
  for (const text of ["1,,0", "1,5.1", "1,23,456", "1__0", ""]) {
    assert.match(collateralPreview(text, "b"), /^Use a number/);
  }
});
