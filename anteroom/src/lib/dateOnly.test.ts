import { describe, expect, it } from "vitest";
import { dateOnly } from "./dateOnly";

describe("dateOnly", () => {
  it("keeps the recorded calendar day across DST, leap days, and year boundaries", () => {
    for (const day of ["2026-03-08", "2026-11-01", "2026-12-31", "2028-02-29"]) {
      const date = dateOnly(day);
      const [year, month, date_] = day.split("-").map(Number);
      expect([date.getFullYear(), date.getMonth() + 1, date.getDate()]).toEqual([year, month, date_]);
    }
  });
});
