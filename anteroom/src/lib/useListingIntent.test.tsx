// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";

const { prefetchListingReads, preloadListingCode } = vi.hoisted(() => ({
  prefetchListingReads: vi.fn(() => Promise.resolve([])),
  preloadListingCode: vi.fn(),
}));
vi.mock("../api/navigationQueries", () => ({ prefetchListingReads }));
vi.mock("../app/pageLoaders", () => ({ preloadListingCode }));

import { useListingIntent } from "./useListingIntent";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("warms the listing on focus and cancels the background reads when focus leaves", async () => {
  const client = new QueryClient();
  function Probe() {
    return <button type="button" {...useListingIntent("item")}>Open</button>;
  }
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Probe /></QueryClientProvider>));
    const button = host.querySelector("button")!;
    await act(async () => button.focus());
    expect(preloadListingCode).toHaveBeenCalledOnce();
    expect(prefetchListingReads).toHaveBeenCalledOnce();
    const [calledClient, id, options] = prefetchListingReads.mock.calls[0] as unknown as [
      QueryClient, string, { signal: AbortSignal; background: boolean },
    ];
    expect(calledClient).toBe(client);
    expect(id).toBe("item");
    expect(options.background).toBe(true);
    expect(options.signal.aborted).toBe(false);
    await act(async () => button.blur());
    expect(options.signal.aborted).toBe(true);
  } finally {
    await act(async () => root.unmount());
    client.clear();
    host.remove();
    vi.clearAllMocks();
  }
});
