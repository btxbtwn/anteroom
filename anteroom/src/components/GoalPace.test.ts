import { describe, expect, it } from "vitest";
import type { SellerGoalProgress } from "../api/home";
import { hasPaceLine, paceDescription, paceSummary } from "./GoalPace";

const money = (value: number) => `$${value.toLocaleString("en-US", { maximumFractionDigits: 2 })}`;

function goal(overrides: Partial<SellerGoalProgress>): SellerGoalProgress {
  return {
    id: "g",
    period: "monthly",
    metric: "profit",
    label: "Monthly profit",
    custom_label: null,
    target: 4000,
    current: 130.25,
    remaining: 3869.75,
    progress_percent: 3.3,
    expected_percent: 93.3,
    pace: "under",
    window_start: "2026-11-01",
    window_end: "2026-11-30",
    days_elapsed: 28,
    days_total: 30,
    days_remaining: 2,
    unit: "currency",
    note: null,
    ...overrides,
  };
}

describe("goal pace copy", () => {
  it("says how far under the pace line a goal is", () => {
    expect(paceDescription(goal({}), money)).toBe("Under pace: $3,601.75 short of where the pace line is.");
    expect(paceSummary(goal({}))).toBe("3% of target · 93% of the month gone");
  });

  it("says how far past the pace line a goal is", () => {
    const ahead = goal({ period: "weekly", current: 3000, progress_percent: 75, expected_percent: 50, pace: "ahead" });
    expect(paceDescription(ahead, money)).toBe("Ahead of pace: $1,000 past where the pace line is.");
  });

  it("names the period when on pace or achieved", () => {
    expect(paceDescription(goal({ period: "quarterly", pace: "on" }), money)).toBe("On pace with the quarter.");
    expect(paceDescription(goal({ period: "yearly", pace: "achieved" }), money)).toBe("Target reached for this year.");
  });

  it("gives sell-through rate no pace line", () => {
    const rate = goal({
      metric: "sell_through_rate",
      unit: "percent",
      target: 60,
      current: 45,
      remaining: 15,
      progress_percent: 75,
      expected_percent: 100,
    });
    expect(hasPaceLine(rate)).toBe(false);
    expect(paceSummary(rate)).toBe("75% of target");
    expect(paceDescription(rate, (v) => `${v}%`)).toBe("Under target: 15% to go.");
  });
});
