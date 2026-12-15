// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { hasPublicAnalyticsLoaded, installPublicAnalytics } from "./publicAnalytics";

function setMeta(name: string, content: string): HTMLMetaElement {
  const meta = document.createElement("meta");
  meta.setAttribute("name", name);
  meta.setAttribute("content", content);
  document.head.appendChild(meta);
  return meta;
}

function fakeWindow(hostname: string): Window & {
  dataLayer?: unknown[];
  gtag?: (...args: unknown[]) => void;
  clarity?: ((...args: unknown[]) => void) & { q?: unknown[][] };
} {
  return { location: { hostname } } as unknown as Window & {
    dataLayer?: unknown[];
    gtag?: (...args: unknown[]) => void;
    clarity?: ((...args: unknown[]) => void) & { q?: unknown[][] };
  };
}

describe("installPublicAnalytics", () => {
  beforeEach(() => {
    document.head.innerHTML = "";
  });

  afterEach(() => {
    document.head.innerHTML = "";
  });

  it("does nothing when no analytics meta tags are present", () => {
    const win = fakeWindow("myanteroom.com");
    installPublicAnalytics(document, win);
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
    expect(hasPublicAnalyticsLoaded(document)).toBe(false);
    expect(win.dataLayer).toBeUndefined();
    expect(win.clarity).toBeUndefined();
  });

  it("skips analytics on localhost and loopback hosts", () => {
    setMeta("anteroom-ga4-id", "G-ABC12345");
    setMeta("anteroom-clarity-id", "abc123def4");
    for (const host of ["localhost", "127.0.0.1", "::1"]) {
      const win = fakeWindow(host);
      installPublicAnalytics(document, win);
      expect(document.head.querySelectorAll("script")).toHaveLength(0);
    }
  });

  it("loads GA4 and Microsoft Clarity once on public hosts and ignores invalid IDs", () => {
    setMeta("anteroom-ga4-id", "G-ABC12345");
    setMeta("anteroom-clarity-id", "abc123def4");
    const win = fakeWindow("myanteroom.com");

    installPublicAnalytics(document, win);
    installPublicAnalytics(document, win);

    const ga4Scripts = document.head.querySelectorAll('script[data-anteroom-analytics="ga4"]');
    const clarityScripts = document.head.querySelectorAll('script[data-anteroom-analytics="clarity"]');
    expect(ga4Scripts).toHaveLength(1);
    expect(ga4Scripts[0].getAttribute("src")).toBe("https://www.googletagmanager.com/gtag/js?id=G-ABC12345");
    expect(clarityScripts).toHaveLength(1);
    expect(clarityScripts[0].getAttribute("src")).toBe("https://www.clarity.ms/tag/abc123def4");
    expect(win.dataLayer).toHaveLength(2);
    expect(Array.from(win.dataLayer![1] as ArrayLike<unknown>)).toEqual(["config", "G-ABC12345"]);
    expect(typeof win.clarity).toBe("function");
    expect(hasPublicAnalyticsLoaded(document)).toBe(true);
  });

  it("ignores malformed analytics IDs", () => {
    setMeta("anteroom-ga4-id", "not-a-ga4-id");
    setMeta("anteroom-clarity-id", "bad/id?x=1");
    const win = fakeWindow("myanteroom.com");

    installPublicAnalytics(document, win);
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
  });
});
