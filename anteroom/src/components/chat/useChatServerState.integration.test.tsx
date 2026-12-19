// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useChatServerState } from "./useChatServerState";

const mocks = vi.hoisted(() => ({
  messages: vi.fn(),
  activity: vi.fn(),
  photos: vi.fn(),
  listing: vi.fn(),
  jobs: vi.fn(),
}));

vi.mock("../../api/client", () => ({
  api: {
    conversations: { activity: mocks.activity, messages: mocks.messages, photos: mocks.photos },
    listings: { get: mocks.listing },
    jobs: { list: mocks.jobs },
  },
}));
vi.mock("../listingSession", () => ({ useListingSessionActive: () => true }));
vi.mock("../listingRevisionSync", () => ({ useListingRevisionSync: () => {} }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const container = document.createElement("div");
document.body.append(container);
let root = createRoot(container);

afterEach(async () => {
  await act(() => root.unmount());
  root = createRoot(container);
  vi.useRealTimers();
  vi.clearAllMocks();
});

function Probe({ busy }: { busy: boolean }) {
  const { messages } = useChatServerState("conv-1", busy);
  return <output>{messages?.length ?? -1}</output>;
}

function mount(busy: boolean) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0 } } });
  mocks.messages.mockResolvedValue([{ id: "m1", role: "user", text: "first" }]);
  mocks.photos.mockResolvedValue([]);
  mocks.listing.mockResolvedValue({ id: "conv-1", current_revision_id: "r1" });
  mocks.jobs.mockResolvedValue([]);
  mocks.activity.mockResolvedValue({ busy: true, message_count: 1, last_message_id: "m1" });
  act(() => root.render(<QueryClientProvider client={client}><Probe busy={busy} /></QueryClientProvider>));
  return client;
}

describe("chat server state under slow polling", () => {
  it("refreshes messages when activity notices a saved message", async () => {
    const client = mount(false);
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
    expect(container.textContent).toBe("1");
    mocks.messages.mockResolvedValue([
      { id: "m1", role: "user", text: "first" },
      { id: "m2", role: "model", text: "second" },
    ]);
    mocks.activity.mockResolvedValue({ busy: false, message_count: 2, last_message_id: "m2" });
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["activity", "conv-1"] });
      await Promise.resolve();
    });
    for (let attempt = 0; attempt < 50 && container.textContent !== "2"; attempt += 1) {
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
    }
    expect(container.textContent).toBe("2");
  });

  it("keeps full message and listing polls to a slow fallback while busy", async () => {
    vi.useFakeTimers();
    mount(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(61_000); });
    const messages = mocks.messages.mock.calls.length;
    const listing = mocks.listing.mock.calls.length;
    // Old 1 s/2 s loops would have made ~60 and ~30 calls in this minute.
    expect(messages).toBeGreaterThan(1);
    expect(messages).toBeLessThanOrEqual(8);
    expect(listing).toBeGreaterThan(1);
    expect(listing).toBeLessThanOrEqual(8);
    expect(mocks.jobs.mock.calls.length).toBeLessThanOrEqual(2);
  });
});
