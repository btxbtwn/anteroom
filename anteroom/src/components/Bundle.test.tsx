import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import { BundlePanel } from "./BundlePanel";
import { listChoice } from "./MarketplacesSection";

function wrap(node: ReturnType<typeof createElement>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderToStaticMarkup(createElement(QueryClientProvider, { client }, node));
}

describe("BundlePanel and marketplace choices", () => {
  it("shows a clear bundled banner on a component listing", () => {
    const html = wrap(
      createElement(BundlePanel, {
        convId: "item-1",
        bundleId: "bundle-1",
        bundleTitle: "Coat and tote bundle",
        isBundle: false,
        onOpenListing: vi.fn(),
      }),
    );
    expect(html).toContain("Part of bundle: Coat and tote bundle");
    expect(html).toContain("Open bundle");
  });

  it("disables unsupported marketplaces in listChoice with the exact reason", () => {
    const choice = listChoice("poshmark", {
      status: { tone: "idle", label: "Not listed" },
      canAct: true,
      listable: true,
      retryIn: 0,
      soldSomewhere: false,
      check: { ready: true, gaps: [], missing: [] },
      bundleReason: "Poshmark single listings require all bundled items to share one department.",
    });
    expect(choice.selectable).toBe(false);
    expect(choice.tone).toBe("muted");
    expect(choice.label).toContain("one department");
  });
});
