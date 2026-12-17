// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { DraftScheduleCadence, DraftScheduleState, ScheduledPublishLog } from "../api/automations";
import { ScheduledDraftsSection } from "./ScheduledDraftsSection";

const state: {
  drafts: DraftScheduleState[];
  logs: ScheduledPublishLog[];
  cadence: DraftScheduleCadence;
} = {
  drafts: [],
  logs: [],
  cadence: {
    daily_limit: 5,
    window_start: "09:00",
    window_end: "17:00",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    timezone: "America/Chicago",
    start_next_day: true,
    configured: true,
    cadence_count: 2,
    next_slots: ["2026-12-07T23:00:00Z"],
  },
};

vi.mock("@tanstack/react-query", () => ({
  useQuery: ({ queryKey }: { queryKey: string[] }) => ({
    data:
      queryKey[0] === "scheduled-drafts"
        ? state.drafts
        : queryKey[0] === "scheduled-draft-logs"
          ? state.logs
          : queryKey[0] === "scheduled-draft-cadence"
            ? state.cadence
            : undefined,
    isLoading: false,
    error: null,
  }),
  useMutation: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));

let container: HTMLDivElement | null = null;
let root: Root | null = null;

beforeEach(() => {
  (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.drafts = [
    {
      conversation_id: "conv-failed-1",
      title: "Vintage Wool Coat",
      ready_to_list: true,
      scheduled_publish_at: "2026-11-30T15:00:00Z",
      scheduled_marketplaces: ["mercari", "depop"],
      scheduled_revision_id: "rev-1",
      scheduled_confirmed_at: "2026-11-29T15:00:00Z",
      scheduled_status: "failed",
      scheduled_error: "Mercari didn't list: Session expired.",
      scheduled_mode: "cadence",
      scheduled_queue_position: 1,
      draft_hold_reason: null,
    },
    {
      conversation_id: "conv-queued-2",
      title: "Canvas Tote Bag",
      ready_to_list: true,
      scheduled_publish_at: "2026-12-02T15:00:00Z",
      scheduled_marketplaces: ["poshmark"],
      scheduled_revision_id: "rev-2",
      scheduled_confirmed_at: "2026-11-29T16:00:00Z",
      scheduled_status: "scheduled",
      scheduled_error: null,
      scheduled_mode: "cadence",
      scheduled_queue_position: 2,
      draft_hold_reason: null,
    },
  ];
  state.logs = [
    {
      id: "log-1",
      conversation_id: "conv-history-3",
      title: "Linen Summer Dress",
      revision_id: "rev-3",
      marketplaces: ["mercari"],
      scheduled_for: "2026-11-29T15:00:00Z",
      status: "failed",
      results: null,
      error: "Mercari didn't list: Session expired.",
      created_at: "2026-11-29T15:01:00Z",
      finished_at: "2026-11-29T15:01:10Z",
    },
  ];
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  container?.remove();
  container = null;
  root = null;
});

function buttonsByText(text: string): HTMLButtonElement[] {
  return Array.from(container?.querySelectorAll("button") ?? []).filter(
    (button) => button.textContent?.trim() === text,
  );
}

describe("ScheduledDraftsSection", () => {
  it("shows Open listing actions on failed, scheduled, and publish history rows", () => {
    const onOpenListing = vi.fn();

    act(() => {
      root?.render(<ScheduledDraftsSection onOpenListing={onOpenListing} />);
    });

    const rowButtons = buttonsByText("Open listing");
    expect(rowButtons).toHaveLength(2);
    expect(rowButtons[0].querySelector("svg")).not.toBeNull();
    const draftList = container?.querySelector('[aria-label="Scheduled drafts"]');
    expect(draftList?.getAttribute("role")).toBe("group");
    expect(draftList?.className).toContain("max-h-80");
    expect(draftList?.className).toContain("overflow-y-auto");

    act(() => {
      rowButtons[0].click();
      rowButtons[1].click();
    });
    expect(onOpenListing).toHaveBeenNthCalledWith(1, "conv-failed-1");
    expect(onOpenListing).toHaveBeenNthCalledWith(2, "conv-queued-2");

    // Expand Scheduled publish history and click its Open listing button.
    const historyTrigger = Array.from(container?.querySelectorAll("button") ?? []).find((btn) =>
      btn.textContent?.includes("Scheduled publish history"),
    );
    expect(historyTrigger).toBeDefined();
    act(() => {
      historyTrigger?.click();
    });

    const allOpenButtons = buttonsByText("Open listing");
    expect(allOpenButtons).toHaveLength(3);
    expect(container?.textContent).toContain("Failed · Mercari didn't list: Session expired.");
    act(() => {
      allOpenButtons[2].click();
    });
    expect(onOpenListing).toHaveBeenNthCalledWith(3, "conv-history-3");
  });
});
