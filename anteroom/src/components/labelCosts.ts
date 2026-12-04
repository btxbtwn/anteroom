import type { LabelPoolSummary } from "../api/contract.gen";

export const LABEL_COSTS_QUERY_KEY = ["label-costs"] as const;
export const MAX_EXPENSE_LABEL_LENGTH = 100;

export interface ResolvedItemCost {
  matchingPools: LabelPoolSummary[];
  primaryPool: LabelPoolSummary | null;
  hasMultipleLinkedLabels: boolean;
  hasManualCost: boolean;
  manualCostValue: number | null;
  effectiveCost: number | null;
  source: "manual" | "label" | "box" | null;
  warnings: string[];
}

export function normalizeExpenseLabel(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, " ");
  return cleaned || null;
}

export function validateExpenseLabel(raw: string): string | null {
  const cleaned = raw.trim().replace(/\s+/g, " ");
  if (!cleaned) return null;
  if (cleaned.includes(",")) return "Label cannot contain a comma.";
  if (cleaned.length > MAX_EXPENSE_LABEL_LENGTH) {
    return `Label must be at most ${MAX_EXPENSE_LABEL_LENGTH} characters.`;
  }
  return null;
}

export function formatPoolAmount(amount: number, currency: string): string {
  const sign = amount < 0 ? "-" : "";
  const formatted = Math.abs(amount).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return currency === "USD" ? `${sign}$${formatted}` : `${sign}${currency} ${formatted}`;
}

function parseNonNegativeNumber(value: string | number | null | undefined): number | null {
  if (value == null || value === "") return null;
  const parsed = typeof value === "number" ? value : Number(String(value).trim());
  if (!Number.isFinite(parsed) || parsed < 0) return null;
  return parsed;
}

export function resolveItemLabelCost(
  labels: readonly string[],
  manualCost: string | number | null | undefined,
  boxCost: number | null | undefined,
  pools: readonly LabelPoolSummary[],
): ResolvedItemCost {
  const byKey = new Map<string, LabelPoolSummary>();
  for (const pool of pools) {
    byKey.set(pool.key.toLowerCase(), pool);
  }
  const seen = new Set<string>();
  const matchingPools: LabelPoolSummary[] = [];
  for (const label of labels) {
    const key = label.trim().toLowerCase();
    if (!key || seen.has(key)) continue;
    const pool = byKey.get(key);
    if (pool) {
      seen.add(key);
      matchingPools.push(pool);
    }
  }
  // Match backend's deterministic selection: USD pools first, then alphabetical key.
  matchingPools.sort((a, b) => {
    const aUsd = a.currencies.includes("USD") ? 0 : 1;
    const bUsd = b.currencies.includes("USD") ? 0 : 1;
    return aUsd - bUsd || a.key.localeCompare(b.key);
  });

  const primaryPool = matchingPools[0] ?? null;
  const hasMultipleLinkedLabels = matchingPools.length > 1;
  const manualCostValue = parseNonNegativeNumber(manualCost);
  const hasManualCost = manualCostValue != null;
  const warnings: string[] = [];

  if (hasMultipleLinkedLabels && primaryPool) {
    const names = matchingPools.map((pool) => pool.label).join(", ");
    warnings.push(`Multiple expense-linked labels (${names}). Using ${primaryPool.label} for cost of goods.`);
  }
  if (primaryPool?.mixed_currencies) {
    warnings.push(
      `Mixed currencies (${primaryPool.currencies.join(", ")}) on ${primaryPool.label}; only ${primaryPool.currency} expenses are included.`,
    );
  }
  if (primaryPool?.pool_exceeded) {
    warnings.push(
      `Manual cost overrides exceed the ${primaryPool.label} expense pool; remaining items are set to $0.00.`,
    );
  }

  if (hasManualCost) {
    return {
      matchingPools,
      primaryPool,
      hasMultipleLinkedLabels,
      hasManualCost: true,
      manualCostValue,
      effectiveCost: manualCostValue,
      source: "manual",
      warnings,
    };
  }
  if (primaryPool && primaryPool.cost_per_unit != null) {
    return {
      matchingPools,
      primaryPool,
      hasMultipleLinkedLabels,
      hasManualCost: false,
      manualCostValue: null,
      effectiveCost: primaryPool.cost_per_unit,
      source: "label",
      warnings,
    };
  }
  const normalizedBox = parseNonNegativeNumber(boxCost);
  if (normalizedBox != null) {
    return {
      matchingPools,
      primaryPool,
      hasMultipleLinkedLabels,
      hasManualCost: false,
      manualCostValue: null,
      effectiveCost: normalizedBox,
      source: "box",
      warnings,
    };
  }
  return {
    matchingPools,
    primaryPool,
    hasMultipleLinkedLabels,
    hasManualCost: false,
    manualCostValue: null,
    effectiveCost: null,
    source: null,
    warnings,
  };
}
