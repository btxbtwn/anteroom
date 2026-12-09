// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LabelsInput } from "./LabelsInput";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

function fakeHistory(allLabels: string[] = ["Bin 4", "Raghouse Tees"]) {
  return {
    allLabels,
    labelColors: {},
    labelPools: [],
    forgetLabel: vi.fn(),
    rememberLabels: vi.fn(),
  };
}

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("LabelsInput", () => {
  it("flushes pending typed label text when unmounted before the blur timer fires", async () => {
    vi.useFakeTimers();
    const onChange = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <LabelsInput
            id="item-labels-1"
            value="Bin 4"
            onChange={onChange}
            resetKey="conv-1"
            history={fakeHistory()}
          />
        </QueryClientProvider>,
      );
    });

    const input = container.querySelector<HTMLInputElement>("#item-labels-1");
    expect(input).not.toBeNull();

    await act(async () => {
      input!.focus();
      setInputValue(input!, "Bin 9");
    });

    await act(async () => {
      input!.blur();
    });

    // Switching listings unmounts LabelsInput before the 120 ms blur timer elapses.
    expect(onChange).not.toHaveBeenCalled();

    await act(async () => {
      root.unmount();
    });

    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith("Bin 4, Bin 9");
  });

  it("flushes pending typed label text to the previous item when resetKey changes during the blur timer", async () => {
    vi.useFakeTimers();
    const onChangeItem1 = vi.fn();
    const onChangeItem2 = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const history = fakeHistory();

    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <LabelsInput
            id="item-labels"
            value="Bin 4"
            onChange={onChangeItem1}
            resetKey="conv-1"
            history={history}
          />
        </QueryClientProvider>,
      );
    });

    const input = container.querySelector<HTMLInputElement>("#item-labels")!;
    await act(async () => {
      input.focus();
      setInputValue(input, "Pending Label");
    });
    await act(async () => {
      input.blur();
    });

    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <LabelsInput
            id="item-labels"
            value="Other Label"
            onChange={onChangeItem2}
            resetKey="conv-2"
            history={history}
          />
        </QueryClientProvider>,
      );
    });

    expect(onChangeItem1).toHaveBeenCalledTimes(1);
    expect(onChangeItem1).toHaveBeenCalledWith("Bin 4, Pending Label");
    expect(onChangeItem2).not.toHaveBeenCalled();
    expect(container.querySelector<HTMLInputElement>("#item-labels")?.value).toBe("");

    await act(async () => {
      root.unmount();
    });
  });

  it("adds only the clicked suggestion and cancels any pending blur commit", async () => {
    vi.useFakeTimers();
    const onChange = vi.fn();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <LabelsInput
            id="item-labels-choose"
            value=""
            onChange={onChange}
            history={fakeHistory(["Raghouse Tees", "Bin 4"])}
          />
        </QueryClientProvider>,
      );
    });

    const input = container.querySelector<HTMLInputElement>("#item-labels-choose")!;
    await act(async () => {
      input.focus();
      setInputValue(input, "rag");
    });

    const option = container.querySelector<HTMLButtonElement>('button[role="option"]');
    expect(option?.textContent).toContain("Raghouse Tees");

    await act(async () => {
      // Even if a touch browser fires blur before click, choosing the option cancels the pending draft commit.
      input.blur();
      option!.click();
    });

    await act(async () => {
      vi.advanceTimersByTime(200);
    });

    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith("Raghouse Tees");

    await act(async () => {
      root.unmount();
    });
  });

  it("keeps suggestion listbox buttons out of Tab order so blurring does not drop dialog focus", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <LabelsInput
            id="item-labels-tab"
            value=""
            onChange={vi.fn()}
            history={fakeHistory(["Raghouse Tees", "Bin 4"])}
          />
        </QueryClientProvider>,
      );
    });

    const input = container.querySelector<HTMLInputElement>("#item-labels-tab")!;
    await act(async () => {
      input.focus();
    });

    const listbox = container.querySelector('[role="listbox"]');
    expect(listbox).not.toBeNull();
    const buttons = Array.from(listbox!.querySelectorAll<HTMLButtonElement>("button"));
    expect(buttons.length).toBeGreaterThanOrEqual(2);
    for (const button of buttons) {
      expect(button.tabIndex).toBe(-1);
    }

    await act(async () => {
      root.unmount();
    });
  });
});
