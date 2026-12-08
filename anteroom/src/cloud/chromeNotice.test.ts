import { describe, expect, it } from "vitest";
import { CHROME_WEB_STORE_URL } from "../api/chromeBridge";
import type { CloudConnection } from "../api/cloudExtension";
import { version as BRIDGE_VERSION } from "../../../anteroom-extension/manifest.json";
import { chromeNotice } from "./chromeNotice";

const bridge = (state: CloudConnection["state"], supportedActions: string[] = [], ok = true): CloudConnection =>
  ({ ok, state, extensionVersion: ok ? BRIDGE_VERSION : "", supportedActions });

describe("chromeNotice", () => {
  it("confirms a Bridge that can run marketplace actions", () => {
    const notice = chromeNotice(bridge("connected", ["poshmark.form.read", "marketplace.actions"]), true);
    expect(notice.button).toBe("Chrome connected");
    expect(notice.message.join(" ")).toContain(`Anteroom Bridge ${BRIDGE_VERSION}`);
    expect(notice.action).toBeUndefined();
  });

  it("keeps an older capable Bridge connected without prompting for unpublished manifest bumps", () => {
    // Manifest bumps land on main before the Chrome Web Store finishes review, so capability checks gate updates.
    const notice = chromeNotice({ ...bridge("connected", ["marketplace.actions", "marketplace.promotions"]), extensionVersion: "0.2.9" }, false);
    expect(notice.button).toBe("Chrome connected");
    expect(notice.message.join(" ")).toContain("Anteroom Bridge 0.2.9");
    expect(notice.action).toBeUndefined();
  });

  it("accepts a Bridge newer than this site", () => {
    const notice = chromeNotice({ ...bridge("connected", ["marketplace.actions"]), extensionVersion: "99.0.0" }, false);
    expect(notice.button).toBe("Chrome connected");
  });

  it("asks for an update when a connected Bridge cannot list", () => {
    const notice = chromeNotice({ ...bridge("connected", ["poshmark.form.read"]), extensionVersion: "0.2.39" }, false);
    expect(notice.button).toBe("Update Bridge");
    expect(notice.message.join(" ")).toContain("Anteroom Bridge 0.2.39 is out of date");
    expect(notice.action).toEqual({ label: "Open Chrome Web Store", href: CHROME_WEB_STORE_URL });
  });

  it("says when Chrome did not approve the request", () => {
    expect(chromeNotice(bridge("disconnected"), true).message.join(" ")).toContain("didn’t approve");
  });

  it("points sellers to Chrome Web Store when the Bridge is missing and mentions Chrome profiles", () => {
    const notice = chromeNotice(bridge("unavailable", [], false), true, "Mozilla/5.0 Chrome/130.0.0.0 Safari/537.36");
    expect(notice.button).toBe("Connect Anteroom Bridge");
    expect(notice.message.join(" ")).toContain("isn’t answering");
    expect(notice.message.join(" ")).toContain("Chrome profile");
    expect(notice.message.join(" ")).toContain("Chrome Web Store");
    expect(notice.message.join(" ")).not.toMatch(/ZIP|chrome:\/\/extensions|managed|Open Anteroom on your computer/);
    expect(notice.action).toEqual({ label: "Install from Chrome Web Store", href: CHROME_WEB_STORE_URL });
  });

  it("guides Safari, Firefox, and mobile browsers to open desktop Google Chrome instead of saying Bridge isn't answering", () => {
    for (const ua of [
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:131.0) Gecko/20100101 Firefox/131.0",
      "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/130.0.0.0 Mobile/15E148 Safari/604.1",
    ]) {
      const notice = chromeNotice(bridge("unavailable", [], false), false, ua);
      expect(notice.message.join(" ")).toContain("Open myanteroom.com in desktop Google Chrome to connect Poshmark, Mercari, and Depop.");
      expect(notice.message.join(" ")).not.toContain("isn’t answering");
      expect(notice.action).toBeUndefined();
    }
  });
});
