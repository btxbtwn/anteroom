import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { IDLE_POLL_MS } from "../../api/polling";
import { useChatServerState } from "./useChatServerState";

type CapturedQuery = {
  queryKey: unknown[];
  queryFn?: unknown;
  refetchInterval?: false | number | ((query: unknown) => number | false);
};
const captured: CapturedQuery[] = [];

vi.mock("@tanstack/react-query", () => ({
  useQueryClient: () => ({}),
  useQuery: (options: CapturedQuery) => {
    captured.push(options);
    return {
      data: options.queryKey[0] === "activity" ? { busy: true } : undefined,
      isLoading: false,
    };
  },
}));

beforeEach(() => { captured.length = 0; });
vi.mock("../listingSession", () => ({ useListingSessionActive: () => true }));

function Status({ localBusy }: { localBusy: boolean }) {
  const { busy } = useChatServerState("listing", localBusy);
  return <span>{String(busy)}</span>;
}

describe("chat activity", () => {
  it("does not show listing operations as a chat request", () => {
    expect(renderToStaticMarkup(<Status localBusy={false} />)).toBe("<span>false</span>");
  });
  it("shows an explicit chat request as busy", () => {
    expect(renderToStaticMarkup(<Status localBusy />)).toBe("<span>true</span>");
  });
});


describe("chat busy polling", () => {
  it("keeps only slow fallback polls and shares the conversation jobs query", () => {
    renderToStaticMarkup(<Status localBusy />);
    const byKey = (key: string) => captured.find((q) => q.queryKey[0] === key)!;
    const messages = byKey("messages");
    const listing = byKey("listing");
    const jobs = byKey("jobs");
    expect(typeof messages.refetchInterval).toBe("function");
    expect(typeof listing.refetchInterval).toBe("function");
    expect((messages.refetchInterval as (q: unknown) => number)({})).toBeGreaterThanOrEqual(IDLE_POLL_MS);
    expect((listing.refetchInterval as (q: unknown) => number)({})).toBeGreaterThanOrEqual(IDLE_POLL_MS);
    expect(jobs.queryKey).toEqual(["jobs", "listing"]);
    expect(jobs.refetchInterval).toBe(false);
  });
});
