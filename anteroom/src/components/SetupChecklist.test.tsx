import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { ChromeBridgeContextProvider, type ChromeBridge } from "../app/chromeBridge";
import { GettingStartedCardView, HostedSetupChecklist } from "./SetupChecklist";

const noop = vi.fn();

describe("GettingStartedCardView", () => {
  it("auto-checks AI ready with a Smart Credits note when managed AI is active", () => {
    const html = renderToStaticMarkup(
      <GettingStartedCardView
        hosted={true}
        managedAI={true}
        providerConfigured={false}
        ebayConnected={false}
        etsyConnected={false}
        bridgeConnected={false}
        chromeMarketplaceConnected={false}
        inventoryCount={0}
        onOpenProviders={noop}
        onOpenConnections={noop}
        onCreateListing={noop}
        onImportListings={noop}
        onDismiss={noop}
      />,
    );
    expect(html).toContain("Getting started");
    expect(html).toContain("1 of 3");
    expect(html).toContain("Included with your plan (uses Smart Credits).");
    expect(html).not.toContain("Set up AI");
    expect(html).toContain("Connect eBay or Etsy");
    expect(html).toContain("Create a listing");
    expect(html).toContain("Import existing listings");
    expect(html).toContain("Dismiss");
  });

  it("offers Set up AI when neither managed AI nor a local provider is configured", () => {
    const html = renderToStaticMarkup(
      <GettingStartedCardView
        hosted={false}
        managedAI={false}
        providerConfigured={false}
        ebayConnected={false}
        etsyConnected={false}
        bridgeConnected={false}
        chromeMarketplaceConnected={false}
        inventoryCount={0}
        onOpenProviders={noop}
        onOpenConnections={noop}
        onCreateListing={noop}
        onImportListings={noop}
        onStartGuide={noop}
        onDismiss={noop}
      />,
    );
    expect(html).toContain("0 of 3");
    expect(html).toContain("Set up AI");
    expect(html).toContain("Setup guide");
  });

  it("reports 3 of 3 when AI, a marketplace, and inventory are all ready", () => {
    const html = renderToStaticMarkup(
      <GettingStartedCardView
        hosted={true}
        managedAI={true}
        providerConfigured={true}
        ebayConnected={true}
        etsyConnected={false}
        bridgeConnected={true}
        chromeMarketplaceConnected={true}
        inventoryCount={4}
        onOpenProviders={noop}
        onOpenConnections={noop}
        onCreateListing={noop}
        onImportListings={noop}
        onDismiss={noop}
      />,
    );
    expect(html).toContain("3 of 3");
    expect(html).toContain("eBay and Chrome marketplaces connected.");
    expect(html).toContain("4 listings in your inventory.");
  });
});

describe("HostedSetupChecklist", () => {
  it("reflects live Chrome Bridge connection state instead of hardcoding false", () => {
    const client = new QueryClient();
    client.setQueryData(["direct-connections"], { accounts: { ebay: { connected: false }, etsy: { connected: false } } });
    const bridge: ChromeBridge = {
      connection: { ok: true, state: "connected", extensionVersion: "0.3.1" },
      notice: { button: "Chrome connected", message: ["Connected to desktop Chrome."] },
      connected: true,
      pending: false,
      outdated: false,
      busy: false,
      connect: vi.fn(),
      disconnect: vi.fn(),
    };
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <ChromeBridgeContextProvider value={bridge}>
          <HostedSetupChecklist
            managedAI={true}
            providerConfigured={true}
            onOpenProviders={noop}
            onOpenConnections={noop}
            onCreate={noop}
          />
        </ChromeBridgeContextProvider>
      </QueryClientProvider>,
    );
    expect(html).toContain("Anteroom Bridge connected in Chrome.");
    expect(html).toContain("Import existing listings");
  });
});
