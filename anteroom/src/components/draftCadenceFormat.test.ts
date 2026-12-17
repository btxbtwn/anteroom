import { describe, expect, it } from "vitest";

import {
  formatCadenceSummary,
  formatCadenceWeekdays,
  formatRelistCadenceSummary,
  formatTimeOfDay,
} from "./draftCadenceFormat";

describe("draftCadenceFormat", () => {
  it("formats 24-hour times into readable 12-hour strings", () => {
    expect(formatTimeOfDay("00:00")).toBe("12:00 AM");
    expect(formatTimeOfDay("09:00")).toBe("9:00 AM");
    expect(formatTimeOfDay("12:30")).toBe("12:30 PM");
    expect(formatTimeOfDay("17:00")).toBe("5:00 PM");
  });

  it("summarizes weekday selections cleanly", () => {
    expect(formatCadenceWeekdays([0, 1, 2, 3, 4, 5, 6])).toBe("Every day");
    expect(formatCadenceWeekdays([0, 1, 2, 3, 4])).toBe("Mon–Fri");
    expect(formatCadenceWeekdays([5, 6])).toBe("Sat–Sun");
    expect(formatCadenceWeekdays([0, 2, 4])).toBe("Mon, Wed, Fri");
  });

  it("formats a concise cadence summary", () => {
    expect(
      formatCadenceSummary({
        configured: true,
        daily_limit: 5,
        window_start: "09:00",
        window_end: "17:00",
        weekdays: [0, 1, 2, 3, 4, 5, 6],
        timezone: "America/Chicago",
        start_next_day: true,
        next_slots: [],
        cadence_count: 2,
      }),
    ).toBe("5/day · 9:00 AM–5:00 PM · Every day · Starts next day");
  });

  it("formats a relist cadence summary when enabled and when off", () => {
    expect(
      formatRelistCadenceSummary({
        preparation_daily_cap: 10,
        configured: true,
        enabled: true,
        window_start: "09:00",
        window_end: "17:00",
        weekdays: [0, 1, 2, 3, 4],
        timezone: "America/Chicago",
        start_next_day: false,
        next_slots: [],
        scheduled_count: 4,
        next_scheduled_at: null,
      }),
    ).toBe("9:00 AM–5:00 PM · Mon–Fri · Includes today");
    expect(
      formatRelistCadenceSummary({
        preparation_daily_cap: 10,
        configured: false,
        enabled: false,
        window_start: "09:00",
        window_end: "17:00",
        weekdays: [0, 1, 2, 3, 4, 5, 6],
        timezone: "America/Chicago",
        start_next_day: false,
        next_slots: [],
        scheduled_count: 0,
        next_scheduled_at: null,
      }),
    ).toBe("Off · 9:00 AM–5:00 PM · Every day");
  });
});
