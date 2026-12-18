import { describe, expect, it } from "vitest";
import { isIgnoredPageError } from "./pageErrors";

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
