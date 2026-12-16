// @vitest-environment happy-dom
import { act, useEffect, useState, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/errorReports", () => ({ reportError: vi.fn() }));
import { KeptPage } from "./KeptPage";
import { usePageActive } from "./pageActive";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
let mounts: number;

function Page({ label }: { label: string }) {
  const [clicks, setClicks] = useState(0);
  const active = usePageActive();
  useEffect(() => { mounts += 1; }, []);
  return (
    <button type="button" data-active={active} onClick={() => setClicks((value) => value + 1)}>
      {label}: {clicks}
    </button>
  );
}

beforeEach(() => {
  mounts = 0;
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.restoreAllMocks();
});

function render(active: boolean, label: string) {
  act(() => root.render(
    <KeptPage active={active} errorLabel="Analytics"><Page label={label} /></KeptPage>,
  ));
}

describe("KeptPage", () => {
  it("keeps a visited page mounted, hidden and inert across switches", () => {
    render(true, "Analytics");
    const button = container.querySelector("button")!;
    act(() => button.click());
    expect(container.textContent).toBe("Analytics: 1");
    expect(mounts).toBe(1);
    expect(container.querySelector("button")?.dataset.active).toBe("true");
    render(false, "Updated while hidden");
    expect(container.firstElementChild?.hasAttribute("hidden")).toBe(true);
    // Hidden parent renders hold the last element instead of re-rendering it.
    expect(container.querySelector("button")?.dataset.active).toBe("false");
    expect(container.textContent).toBe("Analytics: 1");
    render(true, "Updated while hidden");
    expect(container.firstElementChild?.hasAttribute("hidden")).toBe(false);
    expect(container.textContent).toBe("Updated while hidden: 1");
    expect(mounts).toBe(1);
    expect(container.querySelector("button")).toBe(button);
  });

  it("does not mount children before the first visit", () => {
    render(false, "Analytics");
    expect(mounts).toBe(0);
    expect(container.textContent).toBe("");
    render(true, "Analytics");
    expect(mounts).toBe(1);
    expect(container.textContent).toBe("Analytics: 0");
  });

  it("shows an active page through its own layout without an extra box", () => {
    render(true, "Analytics");
    const wrapper = container.firstElementChild!;
    expect(wrapper.className).toBe("contents");
    expect(wrapper.hasAttribute("hidden")).toBe(false);
    render(false, "Analytics");
    expect(container.firstElementChild?.hasAttribute("hidden")).toBe(true);
    expect(container.firstElementChild?.className).toBe("");
  });

  it("keeps a hidden error inside its own boundary and recovers when re-entering", () => {
    let boom = false;
    let errorMounts = 0;
    function Exploding() {
      const active = usePageActive();
      useEffect(() => { errorMounts += 1; }, []);
      if (!active && boom) throw new Error("hidden analytics failed");
      return <p>{active ? "Analytics page" : "Hidden analytics"}</p>;
    }
    function Shell({ active, children = <Exploding /> }: { active: boolean; children?: ReactNode }) {
      return <div><p>Today page</p><KeptPage active={active} errorLabel="Analytics">{children}</KeptPage></div>;
    }
    act(() => root.render(<Shell active />));
    expect(container.textContent).toContain("Today page");
    expect(container.textContent).toContain("Analytics page");
    expect(errorMounts).toBe(1);

    boom = true;
    act(() => root.render(<Shell active={false} />));
    expect(container.textContent).toContain("Today page");
    const hidden = container.querySelector("[hidden]")!;
    expect(hidden.querySelector("[role=alert]")?.textContent).toContain("Analytics couldn’t be shown");
    // Rendering while hidden neither clears the error nor mounts hidden children.
    act(() => root.render(<Shell active={false}><Exploding key="new" /></Shell>));
    expect(container.querySelector("[role=alert]")).not.toBeNull();
    expect(errorMounts).toBe(1);

    act(() => root.render(<Shell active />));
    expect(container.textContent).toContain("Today page");
    expect(container.textContent).toContain("Analytics page");
    expect(container.querySelector("[role=alert]")).toBeNull();
    expect(errorMounts).toBe(2);
  });

  it("resets an active error when entering the page again, not when leaving it", () => {
    let boom = true;
    let errorMounts = 0;
    function Exploding() {
      useEffect(() => { errorMounts += 1; }, []);
      if (boom) throw new Error("analytics failed");
      return <p>Analytics page</p>;
    }
    function Shell({ active }: { active: boolean }) {
      return <div><p>Today page</p><KeptPage active={active} errorLabel="Analytics"><Exploding /></KeptPage></div>;
    }
    act(() => root.render(<Shell active />));
    expect(errorMounts).toBe(0);
    expect(container.querySelector("[role=alert]")?.textContent).toContain("Analytics couldn’t be shown");

    act(() => root.render(<Shell active={false} />));
    expect(container.textContent).toContain("Today page");
    expect(container.querySelector("[role=alert]")?.closest("[hidden]")).not.toBeNull();
    expect(errorMounts).toBe(0);

    boom = false;
    act(() => root.render(<Shell active />));
    expect(container.textContent).toContain("Analytics page");
    expect(container.querySelector("[role=alert]")).toBeNull();
    expect(errorMounts).toBe(1);
  });
});
