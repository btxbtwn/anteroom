import { describe, expect, it } from "vitest";

import type { AutomationDraft } from "../api/automations";
import {
  approvalActionLabel, approvalChangeLines, bodyFromForm, describeActions, describeSchedule, describeTrigger, emptyForm,
  formFromDraft, formatRunTime,
} from "./automationsFormat";

const draft: AutomationDraft = {
  name: "Relist after 60 days",
  prompt: "When an item reaches 60 days listed on eBay and Poshmark, drop the price by 10%.",
  timezone: "America/Los_Angeles",
  schedule: { kind: "daily", time: "09:00" },
  filters: { min_age_days: 60 },
  actions: [
    { type: "price", mode: "percent", value: 10, floor: 15, repeat: "step" },
    { type: "relist" },
  ],
  marketplaces: ["ebay", "poshmark"],
  issues: [],
  ready: true,
};

describe("automations form", () => {
  it("fills the form from a drafted sentence", () => {
    const form = formFromDraft(draft);
    expect(form.kind).toBe("daily");
    expect(form.time).toBe("09:00");
    expect(form.minAge).toBe("60");
    expect(form.priceOn).toBe(true);
    expect(form.priceMode).toBe("percent");
    expect(form.priceValue).toBe("10");
    expect(form.floor).toBe("15");
    expect(form.relist).toBe(true);
    expect(form.marketplaces).toEqual(["ebay", "poshmark"]);
    expect(describeSchedule(draft.schedule, draft.timezone)).toBe("Daily at 09:00 (America/Los_Angeles)");
    expect(form.priceRepeat).toBe("step");
    expect(describeActions(draft.actions)).toBe("drop 10% each cycle, floor $15, relist");
  });

  it("sends a bare sentence for the server to parse", () => {
    const form = emptyForm("UTC");
    form.prompt = "Delist men's t-shirts on eBay on 2026-11-03 at 9:00am.";
    const body = bodyFromForm(form, true);
    expect(body.activate).toBe(true);
    expect(body.prompt).toBe(form.prompt);
    expect(body.actions).toBeUndefined();
    expect(body.schedule).toBeUndefined();
  });

  it("sends the boxes the seller filled in", () => {
    const body = bodyFromForm(formFromDraft(draft), true);
    expect(body.schedule).toEqual({ kind: "daily", time: "09:00" });
    expect(body.actions?.map((action) => action.type)).toEqual(["price", "relist"]);
    expect(body.actions?.[0]).toMatchObject({ mode: "percent", value: 10, floor: 15, repeat: "step" });
    expect(body.marketplaces).toEqual(["ebay", "poshmark"]);
    expect(body.filters?.min_age_days).toBe(60);
    expect(body.activate).toBe(true);
    expect(body.price_repeat).toBe("step");
    expect(body).not.toHaveProperty("require_approval");
  });

  it("keeps regeneration as draft preparation without an approval-off option", () => {
    const form = formFromDraft(draft);
    form.priceRepeat = "once";
    form.regenerate = true;
    const body = bodyFromForm(form, true);
    expect(body.price_repeat).toBe("once");
    expect(body).not.toHaveProperty("require_approval");
    expect(body.actions?.some((action) => action.type === "regenerate")).toBe(true);
  });
});

describe("automation rows", () => {
  it("says when an automation runs and what it picks, in plain words", () => {
    expect(describeTrigger(draft)).toBe("Every day 9:00 AM · listed 60+ days on eBay, Poshmark");
    expect(describeTrigger({
      schedule: { kind: "weekly", time: "18:30", weekdays: [0, 5] },
      filters: { department: "Men", brand: "Levi's" },
      marketplaces: [],
    })).toBe("Every Mon, Sat 6:30 PM · Men, Levi's");
    expect(describeTrigger({
      schedule: { kind: "once", at: "2026-11-03T00:05" },
      filters: { conversation_ids: ["a", "b"] },
      marketplaces: ["mercari"],
    })).toBe("Once Nov 3, 12:05 AM · 2 items on Mercari");
    expect(describeTrigger({ schedule: { kind: "daily" }, filters: {}, marketplaces: ["ebay"] }))
      .toBe("Every day 9:00 AM · on eBay");
    expect(describeTrigger({ schedule: null, filters: {}, marketplaces: [] })).toBe("No schedule yet");
  });

  it("shows run times in the automation's own timezone", () => {
    expect(formatRunTime("2026-11-05T15:00:00+00:00", "America/Chicago")).toBe("Nov 5, 9:00 AM");
    expect(formatRunTime(null, "UTC")).toBe("—");
    expect(formatRunTime("2026-11-05T15:00:00+00:00", "Not/AZone")).not.toBe("—");
  });
});

it.each(["amount", "percent"] as const)("explains an incomplete %s price action in a saved draft", mode => {
  expect(describeActions([{ type: "price", mode, value: null, floor: 5, repeat: "step" }, { type: "regenerate" }]))
    .toBe("price drop amount not set, regenerate");
});

it("explains a price action without a value property", () => {
  expect(describeActions([{ type: "price", mode: "percent" }])).toBe("price drop amount not set");
});

describe("approval formatting", () => {
  it("labels every approval action", () => {
    expect(approvalActionLabel("publish")).toBe("List");
    expect(approvalActionLabel("delist")).toBe("Delist");
    expect(approvalActionLabel("relist")).toBe("Relist");
    expect(approvalActionLabel("update")).toBe("Update");
  });

  it("describes an update's price, fields and marketplace prices", () => {
    expect(approvalChangeLines(null)).toEqual([]);
    expect(approvalChangeLines({
      price: { before: 100, after: 90 },
      fields: [{ field: "title", before: "Old coat", after: "New coat" }],
      marketplaces: [
        { marketplace: "ebay", before: 110, after: 99 },
        { marketplace: "poshmark", before: 100, after: 90 },
      ],
    })).toEqual([
      "Price $100 → $90",
      "Title: Old coat → New coat",
      "Marketplace prices: eBay $110 → $99 · Poshmark $100 → $90",
    ]);
    expect(approvalChangeLines({
      price: null,
      fields: [{ field: "brand", before: null, after: "Patagonia" }],
      marketplaces: [{ marketplace: "ebay", before: 40, after: 40 }],
    })).toEqual(["Brand: not set → Patagonia"]);
  });
});
