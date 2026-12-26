import { describe, expect, it } from "vitest";
import { initialOpenListing } from "./openListing";

describe("open listing", () => {
  it("ignores malformed or traversal ?listing= parameters", () => {
    for (const bad of [
      null,
      "",
      ".",
      "..",
      "../settings/error-logs",
      "abc/../../status",
      "abc?confirm=true",
      "abc#fragment",
      "has space",
      "%2e%2e",
      "a".repeat(65),
    ]) {
      expect(initialOpenListing(bad), String(bad)).toBeNull();
    }
  });
});
