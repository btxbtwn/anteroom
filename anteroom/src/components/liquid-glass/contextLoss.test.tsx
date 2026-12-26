// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { getGlassEngine } from "./engine";
import { GlassLayer } from "./glass-layer";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("releases engine subscriptions and restores a mounted host after context loss", () => {
  const canvases: HTMLCanvasElement[] = [];
  const gl = new Proxy({}, { get: () => () => true });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement, kind: string) {
    if (kind === "webgl2") canvases.push(this);
    return gl as WebGL2RenderingContext;
  });
  const listeners = vi.spyOn(window, "addEventListener");
  const disconnect = vi.spyOn(MutationObserver.prototype, "disconnect");
  const host = document.createElement("div");
  const root = createRoot(host);
  try {
    const engine = getGlassEngine();
    expect(engine).toBeTruthy();
    const resize = listeners.mock.calls.find(([type]) => type === "resize");
    act(() => root.render(<GlassLayer />));
    const lens = host.querySelector("canvas")!;
    host.dataset.glassReady = "";
    host.dataset.glassTone = "dark";
    host.style.setProperty("--glass-bend", "1.1");
    lens.style.scale = "0.9";
    canvases[0].dispatchEvent(new Event("webglcontextlost"));
    expect.soft(host.dataset.glassReady).toBeUndefined();
    expect.soft(host.dataset.glassTone).toBeUndefined();
    expect.soft(host.style.getPropertyValue("--glass-bend")).toBe("");
    expect.soft(lens.style.scale).toBe("");
    expect.soft(disconnect).toHaveBeenCalled();
    expect.soft((resize?.[2] as AddEventListenerOptions)?.signal?.aborted).toBe(true);
    expect(getGlassEngine()).not.toBe(engine);
    canvases[1].dispatchEvent(new Event("webglcontextlost"));
  } finally {
    act(() => root.unmount());
    vi.restoreAllMocks();
  }
});
