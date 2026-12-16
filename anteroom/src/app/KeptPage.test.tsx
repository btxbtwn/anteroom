// @vitest-environment happy-dom
import { act, useEffect, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { KeptPage } from "./KeptPage";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
let mounts: number;

function Page({ label }: { label: string }) {
  const [clicks, setClicks] = useState(0);
  useEffect(() => { mounts += 1; }, []);
  return (
    <button type="button" onClick={() => setClicks((value) => value + 1)}>
      {label}: {clicks}
    </button>
  );
}

beforeEach(() => {
  mounts = 0;
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

function render(active: boolean, label: string) {
  act(() => root.render(<KeptPage active={active}><Page label={label} /></KeptPage>));
}

describe("KeptPage", () => {
  it("keeps a visited page mounted, hidden and inert across switches", () => {
    render(true, "Analytics");
    const button = container.querySelector("button")!;
    act(() => button.click());
    expect(container.textContent).toBe("Analytics: 1");
    expect(mounts).toBe(1);
    render(false, "Updated while hidden");
    expect(container.firstElementChild?.hasAttribute("hidden")).toBe(true);
    // Hidden parent renders hold the last element instead of re-rendering it.
    expect(container.textContent).toBe("Analytics: 1");
    render(true, "Updated while hidden");
    expect(container.firstElementChild?.hasAttribute("hidden")).toBe(false);
    expect(container.textContent).toBe("Updated while hidden: 1");
    expect(mounts).toBe(1);
    expect(container.querySelector("button")).toBe(button);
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
});
