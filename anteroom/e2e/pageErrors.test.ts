import { describe, expect, it, vi } from "vitest";
import { isIgnoredPageError, runPageWithTeardown, type PageLifecycleTarget } from "./pageErrors";

describe("isIgnoredPageError", () => {
  it("ignores benign ResizeObserver loop notices", () => {
    for (const message of [
      "ResizeObserver loop completed with undelivered notifications.",
      "ResizeObserver loop limit exceeded",
      "ResizeObserver loop limit exceeded.",
    ]) {
      expect(isIgnoredPageError(message, "http://127.0.0.1:5184")).toBe(true);
    }
  });

  it("ignores same-origin API reads cancelled by navigation", () => {
    expect(isIgnoredPageError("/127.0.0.1:5184/api/status due to access control checks.", "http://127.0.0.1:5184")).toBe(true);
    expect(isIgnoredPageError("Failed to load http://127.0.0.1:5184/api/status due to access control checks.", "http://127.0.0.1:5184")).toBe(true);
    expect(isIgnoredPageError("https://other.example/api/status due to access control checks.", "http://127.0.0.1:5184")).toBe(false);
  });

  it("keeps real uncaught page errors", () => {
    expect(isIgnoredPageError("TypeError: Cannot read properties of undefined", "http://127.0.0.1:5184")).toBe(false);
    expect(isIgnoredPageError("/127.0.0.1:5184/api/status due to access control checks.", undefined)).toBe(false);
    expect(isIgnoredPageError("ResizeObserver loop completed with undelivered notifications.", undefined)).toBe(true);
  });
});

function createFakePage(unrouteImpl?: PageLifecycleTarget["unrouteAll"]) {
  const listeners = new Set<(error: Error) => void>();
  const unrouteAll = vi.fn(unrouteImpl ?? (async () => {}));
  const page: PageLifecycleTarget = {
    on: (_event, listener) => {
      listeners.add(listener);
    },
    off: (_event, listener) => {
      listeners.delete(listener);
    },
    unrouteAll,
  };
  const emitPageError = (message: string) => {
    for (const listener of [...listeners]) listener(new Error(message));
  };
  return { page, listeners, unrouteAll, emitPageError };
}

describe("runPageWithTeardown", () => {
  it("detaches route handlers with ignoreErrors and removes pageerror listeners on normal exit", async () => {
    const { page, listeners, unrouteAll, emitPageError } = createFakePage(async () => {
      emitPageError("TypeError: teardown noise after test finished");
    });

    const errors = await runPageWithTeardown(page, "http://127.0.0.1:5184", async () => {
      emitPageError("ResizeObserver loop limit exceeded");
      emitPageError("/127.0.0.1:5184/api/status due to access control checks.");
    });

    expect(errors).toEqual([]);
    expect(listeners.size).toBe(0);
    expect(unrouteAll).toHaveBeenCalledTimes(1);
    expect(unrouteAll).toHaveBeenCalledWith({ behavior: "ignoreErrors" });
  });

  it("collects real page errors raised during the test while still unrouting", async () => {
    const { page, listeners, unrouteAll, emitPageError } = createFakePage();

    const errors = await runPageWithTeardown(page, "http://127.0.0.1:5184", async () => {
      emitPageError("ReferenceError: brokenScreen is not defined");
    });

    expect(errors).toEqual(["ReferenceError: brokenScreen is not defined"]);
    expect(listeners.size).toBe(0);
    expect(unrouteAll).toHaveBeenCalledWith({ behavior: "ignoreErrors" });
  });

  it("still unroutes and preserves the test failure when both the test and unrouteAll reject", async () => {
    const { page, listeners, unrouteAll } = createFakePage(async () => {
      throw new Error("Target page, context or browser has been closed");
    });

    await expect(
      runPageWithTeardown(page, "http://127.0.0.1:5184", async () => {
        throw new Error("assertion failed");
      }),
    ).rejects.toThrow("assertion failed");

    expect(listeners.size).toBe(0);
    expect(unrouteAll).toHaveBeenCalledTimes(1);
    expect(unrouteAll).toHaveBeenCalledWith({ behavior: "ignoreErrors" });
  });
});
