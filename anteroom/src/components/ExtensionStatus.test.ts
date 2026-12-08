import { describe, expect, it } from "vitest";
import { extensionConnection } from "./ExtensionStatus";

describe("extensionConnection", () => {
  it("says Chrome is connected when Anteroom Bridge matches this build", () => {
    expect(extensionConnection({ connected: true, up_to_date: true })).toEqual({
      label: "Connected",
      tone: "success",
      detail: "Chrome is running Anteroom Bridge.",
    });
  });

  it("names the extra copy when Chrome has two bridges loaded", () => {
    const view = extensionConnection({
      connected: true,
      up_to_date: true,
      duplicate_bridge: true,
      load_path: "~/Library/Application Support/Anteroom/anteroom-extension",
    });
    expect(view.label).toBe("Two copies loaded");
    expect(view.tone).toBe("warning");
    expect(view.detail).toContain("~/Library/Application Support/Anteroom/anteroom-extension");
    expect(view.detail).toContain("chrome://extensions");
  });

  it("says offline when Chrome has not connected", () => {
    const view = extensionConnection(undefined);
    expect(view.label).toBe("Offline");
    expect(view.tone).toBe("muted");
    expect(view.detail).toContain("Connect Chrome");
  });

  it("stays connected when an earlier extension can still list", () => {
    const view = extensionConnection({
      connected: true,
      up_to_date: false,
      runs_marketplace_actions: true,
      version: "0.2.39",
    });
    expect(view.label).toBe("Connected");
    expect(view.tone).toBe("success");
    expect(view.detail).toContain("0.2.39");
  });

  it("names the versions and points to Chrome Web Store when Chrome's Bridge cannot list", () => {
    const view = extensionConnection({
      connected: true,
      up_to_date: false,
      runs_marketplace_actions: false,
      expected_version: "0.1.297",
      version: "0.1.292",
    });
    expect(view.label).toBe("Outdated");
    expect(view.tone).toBe("warning");
    expect(view.detail).toContain("0.1.297");
    expect(view.detail).toContain("0.1.292");
    expect(view.detail).toContain("Chrome Web Store");
    expect(view.detail).not.toContain("Load unpacked");
  });
});
