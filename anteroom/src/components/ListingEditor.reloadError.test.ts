import { describe, expect, it } from "vitest";
import { reloadFailureMessage } from "./ListingEditor";

describe("reloadFailureMessage", () => {
  it("does not repeat the reload instruction when the server detail already names it", () => {
    expect(reloadFailureMessage("ebay", new Error(
      "eBay’s category fields could not be loaded. Press Reload fields to try again.",
    ))).toBe(
      "eBay fields could not be reloaded: eBay’s category fields could not be loaded. Press Reload fields to try again.",
    );
  });

  it("adds the reload instruction for plain failures and empty errors", () => {
    expect(reloadFailureMessage("ebay", new Error("Could not reach the server."))).toBe(
      "eBay fields could not be reloaded: Could not reach the server. Press Reload fields to try again.",
    );
    expect(reloadFailureMessage("depop", null)).toBe(
      "Depop fields could not be reloaded. Press Reload fields to try again.",
    );
  });
});
