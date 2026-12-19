// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useLabelHistory } from "./LabelsInput";
import { ListingSession } from "./listingSession";

const calls = vi.hoisted(() => ({
  conversations: vi.fn(),
  ui: vi.fn(),
  costs: vi.fn(),
}));

vi.mock("../api/client", () => ({
  api: {
    conversations: { list: calls.conversations },
    settings: { ui: calls.ui },
    businessExpenses: { labelCosts: calls.costs },
  },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => {
  vi.clearAllMocks();
  document.body.innerHTML = "";
});

function HistoryProbe() {
  const history = useLabelHistory(true);
  return <output>{history.allLabels.length}</output>;
}

async function flush() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 15)); });
}

describe("hidden listing session queries", () => {
  it("does not fetch while hidden, ignores invalidations, and refreshes when shown again", async () => {
    calls.conversations.mockResolvedValue([{ id: "c1", vendoo_labels: ["Summer"] }]);
    calls.ui.mockResolvedValue({ recent_vendoo_labels: [], hidden_vendoo_labels: [], label_colors: {} });
    calls.costs.mockResolvedValue({ available_labels: [], pools: [] });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0 } } });
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    const render = async (active: boolean) => {
      await act(async () => {
        root.render(
          <QueryClientProvider client={client}>
            <ListingSession active={active}><HistoryProbe /></ListingSession>
          </QueryClientProvider>,
        );
      });
    };

    await render(false);
    await flush();
    expect(calls.conversations).not.toHaveBeenCalled();
    expect(calls.ui).not.toHaveBeenCalled();
    expect(calls.costs).not.toHaveBeenCalled();

    await render(true);
    await flush();
    expect(calls.conversations).toHaveBeenCalledTimes(1);
    expect(calls.ui).toHaveBeenCalledTimes(1);
    expect(calls.costs).toHaveBeenCalledTimes(1);
    expect(container.textContent).toBe("1");

    await render(false);
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["conversations"] });
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await flush();
    expect(calls.conversations).toHaveBeenCalledTimes(1);

    await render(true);
    await flush();
    expect(calls.conversations).toHaveBeenCalledTimes(2);
    await act(() => root.unmount());
  });
});
