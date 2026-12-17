// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SegmentedTabs } from "./ListingFormControls";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("SegmentedTabs keyboard navigation", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("moves focus and selection with ArrowRight, ArrowLeft, Home, and End", async () => {
    const onChange = vi.fn();
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => {
        root.render(
          <SegmentedTabs
            label="Format"
            value="auction"
            tabs={[
              { id: "fixed", label: "Fixed" },
              { id: "auction", label: "Auction" },
              { id: "offer", label: "Offer" },
            ]}
            onChange={onChange}
          />,
        );
      });
      const buttons = [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
      expect(buttons.map((b) => b.tabIndex)).toEqual([-1, 0, -1]);

      await act(async () => {
        buttons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith("offer");
      expect(document.activeElement).toBe(buttons[2]);

      await act(async () => {
        buttons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith("fixed");
      expect(document.activeElement).toBe(buttons[0]);

      await act(async () => {
        buttons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "Home", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith("fixed");

      await act(async () => {
        buttons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "End", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith("offer");
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});
