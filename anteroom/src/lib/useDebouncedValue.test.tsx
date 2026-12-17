// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { useDebouncedValue } from "./useDebouncedValue";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => vi.useRealTimers());

it("waits for typing to pause before publishing a search value", async () => {
  vi.useFakeTimers();
  function Probe({ value }: { value: string }) {
    return <span>{useDebouncedValue(value, 300)}</span>;
  }
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(<Probe value="s" />));
    for (const value of ["sh", "sho", "shoe", "shoes"]) {
      await act(async () => root.render(<Probe value={value} />));
      await act(async () => { vi.advanceTimersByTime(100); });
    }
    expect(host.textContent).toBe("s");
    await act(async () => { vi.advanceTimersByTime(199); });
    expect(host.textContent).toBe("s");
    await act(async () => { vi.advanceTimersByTime(1); });
    expect(host.textContent).toBe("shoes");
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
