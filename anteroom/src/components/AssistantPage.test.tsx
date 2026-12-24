import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { AssistantChanges, AssistantMessage } from "../api/assistant";
import { changeValue, changesHeading } from "./AssistantChangesCard";
import { ASSISTANT_STARTERS, AssistantPage, askNow, greeting, linkedListingId, liveParts, type QueuedQuestion } from "./AssistantPage";

const { useQuery } = vi.hoisted(() => ({ useQuery: vi.fn() }));
vi.mock("@tanstack/react-query", () => ({
  useQuery,
  useMutation: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
  useQueryClient: () => ({ invalidateQueries: vi.fn(), getQueryData: vi.fn(), setQueryData: vi.fn() }),
}));
// The markdown bundle is lazy; render the text itself so the page can be read synchronously.
vi.mock("./ChatMarkdown", () => ({ CHAT_PROSE_CLASS: "", ChatMarkdown: ({ text }: { text: string }) => <p>{text}</p> }));

function render(turns: AssistantMessage[] | undefined, state: { isLoading?: boolean; error?: Error } = {}) {
  useQuery.mockReturnValue({
    data: turns, isLoading: Boolean(state.isLoading), isError: Boolean(state.error), error: state.error ?? null,
  });
  return renderToStaticMarkup(<AssistantPage onOpenProviders={vi.fn()} onOpenListing={vi.fn()} />);
}

describe("AssistantPage", () => {
  it("opens with what it reads and questions to start from", () => {
    const html = render([]);
    expect(html).toContain(`>${greeting()}</h1>`);
    // Just the greeting above the box; the change cards say what is reviewed.
    expect(html).not.toContain("You review every change");
    expect(html).not.toContain("Recent chats");
    for (const starter of ASSISTANT_STARTERS) expect(html).toContain(starter.text);
    // The business note and the memory list live in Settings → Assistant now.
    expect(html).not.toContain("About your business");
  });

  it("offers the latest chats to pick back up, and the full history when there are more", () => {
    const threads = Array.from({ length: 4 }, (_, index) => ({
      id: `t${index}`, title: `Chat ${index}`, created_at: null, updated_at: null,
    }));
    useQuery.mockImplementation(({ queryKey }: { queryKey: readonly string[] }) => ({
      data: queryKey[1] === "threads" ? threads : [], isLoading: false, isError: false, error: null,
    }));
    const html = renderToStaticMarkup(
      <AssistantPage onOpenProviders={vi.fn()} onOpenListing={vi.fn()} onShowHistory={vi.fn()} />,
    );
    useQuery.mockReset();
    expect(html).toContain('aria-label="Recent chats"');
    for (const title of ["Chat 0", "Chat 1", "Chat 2"]) expect(html).toContain(title);
    expect(html).not.toContain("Chat 3");
    expect(html).toContain(">Show all</button>");
  });

  it("greets by the time of day", () => {
    const at = (hour: number) => greeting("", new Date(2026, 10, 7, hour));
    expect([at(4), at(5), at(11), at(12), at(17), at(18), at(23)]).toEqual([
      "Good evening", "Good morning", "Good morning", "Good afternoon", "Good afternoon", "Good evening", "Good evening",
    ]);
  });

  it("greets the seller by the name they asked to be called", () => {
    const evening = new Date(2026, 10, 7, 20);
    expect(greeting("Cristian", evening)).toBe("Good evening, Cristian");
    expect(greeting("  ", evening)).toBe("Good evening");
    useQuery.mockImplementation(({ queryKey }: { queryKey: readonly string[] }) => ({
      data: queryKey[1] === "name" ? { name: "Cristian" } : [], isLoading: false, isError: false, error: null,
    }));
    const html = renderToStaticMarkup(<AssistantPage onOpenProviders={vi.fn()} onOpenListing={vi.fn()} />);
    useQuery.mockReset();
    expect(html).toContain(`>${greeting("Cristian")}</h1>`);
  });

  it("shows the saved conversation; threads, not a clear button, start over", () => {
    const html = render([
      { id: "q", role: "user", text: "What sold last week?", created_at: null },
      { id: "a", role: "assistant", text: "Three items for $96.", created_at: null },
    ]);
    expect(html).toMatch(/data-message-role="user".*<p>What sold last week\?<\/p>/);
    expect(html).toMatch(/data-message-role="assistant".*<p>Three items for \$96\.<\/p>/);
    expect(html).not.toContain("Clear conversation");
    expect(html).not.toContain('aria-label="Example questions"');
  });

  it("shows proposed changes before and after with Apply, and only the outcome once settled", () => {
    const changes: AssistantChanges = {
      status: "proposed",
      items: [
        { listing_id: "abc", title: "Chore Coat", fields: [
          { field: "asking", old: 120, new: 100 },
          { field: "cost", old: null, new: 4.5 },
          { field: "labels", old: [], new: ["Sale", "Bin 2"] },
          { field: "ebay_size", old: "34", new: "M" },
        ] },
        { listing_id: "def", title: "501 Jeans", fields: [{ field: "box", old: "Raghouse · Denim", new: null }] },
      ],
    };
    const answer = (value: AssistantChanges): AssistantMessage[] => [
      { id: "a", role: "assistant", text: "Ready to review.", created_at: null, changes: value },
    ];
    const proposed = render(answer(changes));
    expect(proposed).toContain("Proposed changes to 2 listings");
    expect(proposed).toContain('<a class="assistant-change-title" href="#listing-abc">Chore Coat</a>');
    expect(proposed).toContain('<span class="assistant-change-old">$120</span>');
    expect(proposed).toContain('<span class="assistant-change-new">$100</span>');
    expect(proposed).toContain('<span class="assistant-change-new">$4.50</span>');
    expect(proposed).toContain('<span class="assistant-change-new">Sale, Bin 2</span>');
    expect(proposed).toContain('<span class="assistant-change-label">eBay size</span>');
    expect(proposed).toContain(">Apply</button>");

    const applied = render(answer({
      status: "applied",
      items: [changes.items[0], { ...changes.items[1], skipped: "It is no longer in Anteroom." }],
    }));
    expect(applied).toContain("Applied to 1 listing, 1 skipped");
    expect(applied).toContain("Not changed. It is no longer in Anteroom.");
    expect(applied).not.toContain(">Apply</button>");
    expect(changesHeading({ ...changes, status: "dismissed" })).toBe("Dismissed. Nothing was changed.");
    expect(changeValue("title", "")).toBe("none");
  });

  it("holds the welcome back while the conversation loads, and reports a failed load", () => {
    expect(render(undefined, { isLoading: true })).not.toContain('aria-label="Example questions"');
    const errorHtml = render(undefined, { error: new Error("Anteroom is not running") });
    expect(errorHtml).toContain("Anteroom is not running");
    expect(errorHtml).toMatch(/<p role="alert" class="text-destructive-foreground text-sm">Anteroom is not running<\/p>/);
  });

  it("renders visible keyboard focus rings on starter and recent-chat buttons", () => {
    const threads = [{ id: "t0", title: "Chat 0", created_at: null, updated_at: null }];
    useQuery.mockImplementation(({ queryKey }: { queryKey: readonly string[] }) => ({
      data: queryKey[1] === "threads" ? threads : [], isLoading: false, isError: false, error: null,
    }));
    const html = renderToStaticMarkup(
      <AssistantPage onOpenProviders={vi.fn()} onOpenListing={vi.fn()} />,
    );
    useQuery.mockReset();
    const startersList = html.slice(html.indexOf('aria-label="Example questions"'), html.indexOf("</ul>"));
    const recentList = html.slice(html.indexOf('aria-label="Recent chats"'));
    expect(startersList).toContain("focus-visible:ring-2 focus-visible:ring-ring");
    expect(recentList).toContain("focus-visible:ring-2 focus-visible:ring-ring");
  });

  it("reads the listing an answer links to, and leaves other links alone", () => {
    expect(linkedListingId("#listing-674fb62ea1fb")).toBe("674fb62ea1fb");
    expect(linkedListingId("https://example.com/#listing-abc")).toBeNull();
    expect(linkedListingId("#listing-")).toBeNull();
    expect(linkedListingId("#0a398113547b")).toBe("0a398113547b");
    expect(linkedListingId("#notes")).toBeNull();
    expect(linkedListingId(undefined)).toBeNull();
  });

  it("draws a question or an answer once when the saved conversation catches up mid-answer", () => {
    const turn = (role: "user" | "assistant", text: string): AssistantMessage => ({ id: text, role, text, created_at: null });
    const earlier = [turn("user", "Same question"), turn("assistant", "First answer")];
    const live = { question: "Same question", asked: 2, answer: "Second", status: "" };
    // Nothing saved yet: the page draws both itself.
    expect(liveParts(live, earlier)).toEqual({ question: true, answer: true });
    // The question arrived with a refresh, even though it reads the same as an earlier one.
    expect(liveParts(live, [...earlier, turn("user", "Same question")])).toEqual({ question: false, answer: true });
    // So did the finished answer.
    expect(liveParts(live, [...earlier, turn("user", "Same question"), turn("assistant", "Second answer")]))
      .toEqual({ question: false, answer: false });
    // An answer picked back up never draws its question, which is already saved.
    const resumed = { ...live, question: null };
    expect(liveParts(resumed, [...earlier, turn("user", "Same question")])).toEqual({ question: false, answer: true });
    expect(liveParts(resumed, earlier)).toEqual({ question: false, answer: false });
  });

  it("holds a follow-up asked while an answer is being written, and sends it after", () => {
    const held: QueuedQuestion = { id: "q", text: "And last week?", createdAt: "", threadId: "t" };
    // Asking mid-answer used to be dropped without a word; now it waits its turn.
    expect(askNow(true, [])).toBe("queue");
    expect(askNow(false, [])).toBe("send");
    // A question never jumps ahead of one already waiting.
    expect(askNow(false, [held])).toBe("queue");
  });

  it("shows onboarding-friendly starter prompts when the seller has no inventory yet", () => {
    useQuery.mockReturnValue({ data: [], isLoading: false, isError: false, error: null });
    const html = renderToStaticMarkup(<AssistantPage hasInventory={false} onOpenProviders={vi.fn()} onOpenListing={vi.fn()} />);
    expect(html).toContain("How do I connect my marketplaces and create my first listing?");
    expect(html).toContain("How do I import my existing listings from eBay, Etsy, or Poshmark?");
    expect(html).not.toContain("What has been listed longest, and what should I do with it?");
  });

  it("renders inline visual blocks attached to an assistant answer", () => {
    const html = render([
      {
        id: "v1",
        role: "assistant",
        text: "Last month was up 18%.",
        created_at: null,
        visuals: [
          {
            type: "metric_strip",
            title: "Last month",
            metrics: [{ label: "Revenue", value: "$1,420", change: "+18%", tone: "positive" }],
          },
        ],
      },
    ]);
    expect(html).toContain("Last month was up 18%.");
    expect(html).toContain("Last month");
    expect(html).toContain("$1,420");
    expect(html).toContain("+18%");
  });
});
