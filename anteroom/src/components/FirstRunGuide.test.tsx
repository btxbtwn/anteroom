// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { FirstRunGuide, SETUP_GUIDE_STEPS } from "./FirstRunGuide";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("omits Brave Search from first-run onboarding", () => {
  expect(SETUP_GUIDE_STEPS.map((s) => s.id)).not.toContain("brave");
  expect(SETUP_GUIDE_STEPS.map((s) => s.id)).toContain("marketplaces");
});

it.each(["Listing AI", "Marketplaces", "How Anteroom works"])("uses supported controls and marketplaces in %s", async step => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  client.setQueryData(["settings-provider"], { primary: "mimo", masked_key: "•••• fixture" });
  client.setQueryData(["ai-keys"], { providers: [] });
  client.setQueryData(["direct-connections"], { accounts: { ebay: { connected: false }, etsy: { connected: false } } });
  const host = document.createElement("div"); document.body.append(host);
  const root = createRoot(host);
  const onClose = vi.fn();
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><FirstRunGuide providerConfigured chromeAvailable={false} extensionConnected={false} onClose={onClose} onCreateListing={() => false} /></QueryClientProvider>));
    expect(onClose).not.toHaveBeenCalled();
    await act(async () => [...host.querySelectorAll<HTMLButtonElement>(".setup-guide-rail button")].find(button => button.textContent?.includes(step))!.click());
    const text = host.querySelector(".setup-guide-main")!.textContent!;
    if (step === "Listing AI") {
      expect(text).not.toContain("The other becomes the fallback");
      expect(text).toContain("Claude");
    } else if (step === "Marketplaces") {
      for (const name of ["eBay", "Etsy", "Poshmark", "Mercari", "Depop"]) expect(text).toContain(name);
      expect(text).not.toContain("Vinted");
      expect(text).not.toContain("Sellwild");
    } else {
      expect(text).toContain("New listing");
      expect(text).not.toContain("Compose starts");
      expect(text).not.toContain("Footer");
    }
  } finally {
    await act(async () => root.unmount());
    client.clear(); host.remove();
  }
});
