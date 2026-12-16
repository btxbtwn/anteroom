import { describe, expect, it } from "vitest";
import type { MeasurementReadResult } from "./api/types";
import { applyReading, readEach, readingSuggestion } from "./measurementReading";

describe("applyReading", () => {
  it("fills blank fields with accepted readings and names the rest", () => {
    const outcome = applyReading("pants", { waist: "15" }, {
      photos_read: 2,
      measurements: {
        waist: { status: "accepted", value: 16.25, reads: [16.25, 16.125] },
        rise: { status: "cannot_read", reads: ["cannot read", 10.25] },
        inseam: { status: "accepted", value: 27.25, reads: [27.25, 27.25] },
        legOpening: { status: "disagree", reads: [6.25, 7] },
      },
    });
    expect(outcome.measurements).toEqual({ waist: "15", inseam: "27.25" });
    expect(outcome.suggested).toEqual(["inseam"]);
    expect(outcome.note).toBe("Filled from the photos. Check them. Measure by hand: Rise, Leg Opening.");
  });

  it("says so when no photo had a yardstick", () => {
    const outcome = applyReading("top", {}, { photos_read: 0, measurements: {} });
    expect(outcome.measurements).toEqual({});
    expect(outcome.note).toBe("No yardstick photo found.");
  });

  it("says the yardstick could not be read, without naming the model", () => {
    const outcome = applyReading("top", {}, {
      photos_read: 1,
      measurements: { pitToPit: { status: "cannot_read", reads: ["cannot read", "cannot read"] } },
    });
    expect(outcome.note).toBe("The yardstick could not be read. Measure by hand: Pit to Pit, Length, Sleeve.");
  });

  it("ignores a provider name an older server still sends", () => {
    const outcome = applyReading("top", {}, {
      photos_read: 1,
      reader: "OpenRouter (google/gemini-flash-latest)",
      measurements: { pitToPit: { status: "accepted", value: 20.5, reads: [20.5, 20.5] } },
    } as MeasurementReadResult);
    expect(outcome.note).toBe("Filled from the photos. Check them. Measure by hand: Length, Sleeve.");
    expect(readingSuggestion("top", outcome)).not.toMatch(/openrouter|gemini|google/i);
  });

  it("does not fill an agreed value that needs checking by hand, and names its value and reason", () => {
    const outcome = applyReading("top", {}, {
      photos_read: 1,
      measurements: {
        pitToPit: {
          status: "check_by_hand",
          value: 12.5,
          reads: [12.5, 12.625],
          reason: "below the usual 14–24 in for a size M top",
        },
        length: { status: "cannot_read", reads: ["cannot read", "cannot read"] },
      },
    });
    expect(outcome.measurements).toEqual({});
    expect(outcome.suggested).toEqual([]);
    expect(outcome.note).toBe(
      "Nothing was filled from the photos. "
      + "Check by hand: Pit to Pit — read 12.5 in: below the usual 14–24 in for a size M top. "
      + "Measure by hand: Length, Sleeve.",
    );
    expect(readingSuggestion("top", outcome)).toContain("Pit to Pit — read 12.5 in");
  });
});

describe("readingSuggestion", () => {
  it("lists what was read for blank fields and what to measure by hand", () => {
    const outcome = applyReading("pants", { waist: "15" }, {
      photos_read: 2,
      measurements: {
        inseam: { status: "accepted", value: 27.25, reads: [27.25, 27.25] },
        rise: { status: "cannot_read", reads: ["cannot read", 10.25] },
      },
    });
    expect(readingSuggestion("pants", outcome)).toBe("From the photos: Inseam 27.25 in. Measure by hand: Rise, Leg Opening.");
  });

  it("passes the plain note through when nothing new was read", () => {
    const outcome = applyReading("top", {}, { photos_read: 0, measurements: {} });
    expect(readingSuggestion("top", outcome)).toBe("No yardstick photo found.");
  });
});

describe("readEach", () => {
  it("runs all items concurrently so model reads overlap", async () => {
    let active = 0;
    let peak = 0;
    const seen: number[] = [];
    const gates: Array<() => void> = [];
    const pending = readEach([1, 2, 3, 4], async (item) => {
      active += 1;
      peak = Math.max(peak, active);
      await new Promise<void>((resolve) => { gates.push(resolve); });
      seen.push(item);
      active -= 1;
    });
    expect(peak).toBe(4);
    gates.forEach((release) => release());
    await pending;
    expect(seen.sort((a, b) => a - b)).toEqual([1, 2, 3, 4]);
  });

  it("does not start work when already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    const started: number[] = [];
    await readEach([1, 2, 3], async (item) => {
      started.push(item);
    }, controller.signal);
    expect(started).toEqual([]);
  });
});
