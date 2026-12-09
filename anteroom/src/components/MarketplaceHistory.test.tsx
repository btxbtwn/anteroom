import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { MarketplaceHistory, formatHistoryPrice, historyEventLabel } from "./MarketplaceHistory";

describe("MarketplaceHistory", () => {
  it("renders nothing when a marketplace has no history events", () => {
    expect(renderToStaticMarkup(<MarketplaceHistory marketplace="ebay" events={[]} />)).toBe("");
  });

  it("renders a single compact row when there is one event", () => {
    const html = renderToStaticMarkup(
      <MarketplaceHistory
        marketplace="ebay"
        events={[{ id: "live-1", marketplace: "ebay", type: "listed", at: "2026-12-05T18:30:00+00:00", price: 45 }]}
      />,
    );
    expect(html).toContain('data-marketplace-history="ebay"');
    expect(html).toContain("Listed");
    expect(html).toContain("$45");
    expect(html).toContain('dateTime="2026-12-05T18:30:00+00:00"');
    expect(html).not.toContain("History (");
  });

  it("renders a collapsible summary with count when there are multiple events", () => {
    const html = renderToStaticMarkup(
      <MarketplaceHistory
        marketplace="poshmark"
        events={[
          { id: "delist-1", marketplace: "poshmark", type: "delisted", at: "2026-12-09T14:00:00+00:00", price: 32.5 },
          { id: "list-1", marketplace: "poshmark", type: "listed", at: "2026-12-01T10:00:00+00:00", price: 32.5 },
        ]}
      />,
    );
    expect(html).toContain('data-marketplace-history="poshmark"');
    expect(html).toContain("Delisted");
    expect(html).toContain("History (2)");
  });

  it("formats plain-English labels and prices", () => {
    expect(historyEventLabel("listed")).toBe("Listed");
    expect(historyEventLabel("delisted")).toBe("Delisted");
    expect(historyEventLabel("relisted")).toBe("Relisted");
    expect(historyEventLabel("sold")).toBe("Sold");
    expect(historyEventLabel("already_gone")).toBe("Already gone");
    expect(historyEventLabel("marked_not_listed")).toBe("Marked not listed");
    expect(formatHistoryPrice(45)).toBe("$45");
    expect(formatHistoryPrice(45.5)).toBe("$45.50");
  });
});
