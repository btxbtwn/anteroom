import { describe, expect, it } from "vitest";
import type { LabelPoolSummary } from "../api/contract.gen";
import {
  formatPoolAmount,
  normalizeExpenseLabel,
  resolveItemLabelCost,
  validateExpenseLabel,
} from "./labelCosts";

function makePool(overrides: Partial<LabelPoolSummary> = {}): LabelPoolSummary {
  return {
    label: "InPersonThrifting",
    key: "inpersonthrifting",
    currency: "USD",
    currencies: ["USD"],
    mixed_currencies: false,
    expense_count: 1,
    total_spent_cents: 6400,
    spent: 64,
    item_count: 10,
    total_units: 10,
    sold_units: 0,
    pooled_units: 10,
    overridden_units: 0,
    overridden_cost_cents: 0,
    remaining_pool_cents: 6400,
    cost_per_unit: 6.4,
    pool_exceeded: false,
    multi_label_item_count: 0,
    returned: 0,
    profit: -64,
    roi: -1,
    warnings: [],
    ...overrides,
  };
}

describe("labelCosts helpers", () => {
  it("normalizes and validates expense labels", () => {
    expect(normalizeExpenseLabel("   ")).toBeNull();
    expect(normalizeExpenseLabel("  InPerson   Thrifting  ")).toBe("InPerson Thrifting");
    expect(validateExpenseLabel("")).toBeNull();
    expect(validateExpenseLabel("InPersonThrifting")).toBeNull();
    expect(validateExpenseLabel("A, B")).toMatch(/comma/i);
    expect(validateExpenseLabel("x".repeat(101))).toMatch(/100/);
  });

  it("formats USD and non-USD pool amounts", () => {
    expect(formatPoolAmount(6.4, "USD")).toBe("$6.40");
    expect(formatPoolAmount(-12.8, "USD")).toBe("-$12.80");
    expect(formatPoolAmount(6.4, "CAD")).toBe("CAD 6.40");
    expect(formatPoolAmount(-12.8, "CAD")).toBe("-CAD 12.80");
  });

  it("follows manual > label precedence", () => {
    const pool = makePool();
    expect(resolveItemLabelCost(["InPersonThrifting"], "12.50", [pool])).toMatchObject({
      source: "manual",
      effectiveCost: 12.5,
      primaryPool: pool,
    });
    expect(resolveItemLabelCost(["inpersonthrifting"], "", [pool])).toMatchObject({
      source: "label",
      effectiveCost: 6.4,
      primaryPool: pool,
    });
    expect(resolveItemLabelCost(["UnlinkedLabel"], "", [pool])).toMatchObject({
      source: null,
      effectiveCost: null,
      primaryPool: null,
    });
  });

  it("picks deterministically and warns when multiple expense-linked labels or mixed currencies exist", () => {
    const alpha = makePool({
      label: "AlphaHaul",
      key: "alphahaul",
      currencies: ["CAD", "USD"],
      mixed_currencies: true,
      cost_per_unit: 5,
    });
    const beta = makePool({
      label: "BetaHaul",
      key: "betahaul",
      cost_per_unit: 8,
    });
    const resolved = resolveItemLabelCost(["BetaHaul", "AlphaHaul"], "", [beta, alpha]);
    expect(resolved.primaryPool?.label).toBe("AlphaHaul");
    expect(resolved.hasMultipleLinkedLabels).toBe(true);
    expect(resolved.effectiveCost).toBe(5);
    expect(resolved.warnings.some((w) => w.includes("Multiple expense-linked labels"))).toBe(true);
    expect(resolved.warnings.some((w) => w.includes("Mixed currencies"))).toBe(true);
  });

  it("matches item labels with repeated spaces to normalized expense pools (#2689)", () => {
    const pool = makePool({
      label: "Spaced Label",
      key: "spaced label",
      cost_per_unit: 12.34,
    });
    expect(resolveItemLabelCost(["Spaced  Label"], "", [pool])).toMatchObject({
      source: "label",
      effectiveCost: 12.34,
      primaryPool: pool,
    });
  });
});
