// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import type { AssistantVisualBlock } from "../api/assistant";
import { AssistantVisuals, formatVisualValue } from "./AssistantVisuals";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("formatVisualValue", () => {
  it("formats currency, percent, days, and count cleanly including negatives", () => {
    expect(formatVisualValue(1420, "currency")).toBe("$1,420");
    expect(formatVisualValue(-15.5, "currency")).toBe("-$15.50");
    expect(formatVisualValue(48, "percent")).toBe("48%");
    expect(formatVisualValue(48.25, "percent")).toBe("48.3%");
    expect(formatVisualValue(14, "days")).toBe("14d");
    expect(formatVisualValue(1240, "count")).toBe("1,240");
  });
});

describe("AssistantVisuals", () => {
  it("renders metric strips, bar charts, and collapsible listing tables", () => {
    const blocks: AssistantVisualBlock[] = [
      {
        type: "metric_strip",
        title: "Last month",
        metrics: [
          { label: "Revenue", value: "$1,420", change: "+18%", tone: "positive", hint: "28 sales" },
          { label: "Refunds", value: "$45", change: "+2", tone: "negative" },
        ],
      },
      {
        type: "bar_chart",
        title: "Profit by brand",
        unit: "currency",
        note: "Sales with cost recorded",
        bars: [
          { label: "Patagonia", value: 420.5, detail: "12 sales", listing_id: "item-1" },
          { label: "Clearance", value: -15.25 },
        ],
      },
      {
        type: "listing_table",
        title: "Longest listed",
        columns: ["Title", "Asking", "Days"],
        rows: Array.from({ length: 10 }, (_, index) => ({
          listing_id: index === 0 ? "item-1" : undefined,
          cells: [`Item ${index + 1}`, `$${20 + index}`, `${100 + index}d`],
        })),
      },
    ];

    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    try {
      act(() => {
        root.render(<AssistantVisuals blocks={blocks} />);
      });

      expect(host.textContent).toContain("Last month");
      expect(host.textContent).toContain("$1,420");
      expect(host.textContent).toContain("+18%");

      expect(host.textContent).toContain("Profit by brand");
      expect(host.textContent).toContain("$420.50");
      expect(host.textContent).toContain("-$15.25");

      const links = Array.from(host.querySelectorAll("a"));
      expect(links.some((a) => a.textContent === "Patagonia" && a.getAttribute("href") === "#listing-item-1")).toBe(true);
      expect(links.some((a) => a.textContent === "Item 1" && a.getAttribute("href") === "#listing-item-1")).toBe(true);

      expect(host.textContent).not.toContain("Item 10");
      const toggle = host.querySelector("button");
      expect(toggle?.textContent).toBe("Show all 10");

      act(() => {
        toggle?.click();
      });
      expect(host.textContent).toContain("Item 10");
      expect(toggle?.textContent).toBe("Show fewer");

      act(() => {
        toggle?.click();
      });
      expect(host.textContent).not.toContain("Item 10");
    } finally {
      act(() => {
        root.unmount();
      });
      host.remove();
    }
  });
});
