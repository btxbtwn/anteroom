// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { ConnectorPage } from "./ConnectorPage";

it("clears a transient connector error when polling recovers", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("pywebview", { api: { connector_status: vi.fn().mockRejectedValueOnce(new Error()).mockResolvedValue({ connection: "connected" }) } });
  const container = document.createElement("div");
  const root = createRoot(container);
  try {
    await act(async () => root.render(<ConnectorPage email="test@example.com" onSignOut={async () => {}} />));
    expect(container.textContent).toContain("Could not read");
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(container.textContent).toContain("Connected to Anteroom");
    expect(container.textContent).not.toContain("Could not read");
  } finally {
    act(() => root.unmount());
    vi.unstubAllGlobals();
    vi.useRealTimers();
  }
});
