const GA4_ID_RE = /^G-[A-Z0-9]{4,20}$/;
const CLARITY_ID_RE = /^[A-Za-z0-9]{6,32}$/;
const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);

type ClarityQueueFn = ((...args: unknown[]) => void) & { q?: unknown[][] };

type AnalyticsWindow = Window & {
  dataLayer?: unknown[];
  gtag?: (...args: unknown[]) => void;
  clarity?: ClarityQueueFn;
};

function readMeta(doc: Document, name: string, pattern: RegExp): string {
  const value = doc.querySelector(`meta[name="${name}"]`)?.getAttribute("content")?.trim() ?? "";
  return pattern.test(value) ? value : "";
}

function appendExternalScript(doc: Document, key: string, src: string): void {
  if (doc.querySelector(`script[data-anteroom-analytics="${key}"]`)) return;
  const script = doc.createElement("script");
  script.async = true;
  script.src = src;
  script.setAttribute("data-anteroom-analytics", key);
  doc.head.appendChild(script);
}

/** Whether GA4 or Microsoft Clarity has been injected into this document. */
export function hasPublicAnalyticsLoaded(doc: Document = document): boolean {
  return Boolean(doc.querySelector("script[data-anteroom-analytics]"));
}

/**
 * Load optional GA4 and Microsoft Clarity scripts on the public landing page.
 *
 * Driven strictly by server-injected <meta> tags (off by default) and never
 * called inside signed-in seller workspaces, local dev, or sandboxes.
 */
export function installPublicAnalytics(doc: Document = document, win: Window = window): void {
  const hostname = win.location?.hostname?.toLowerCase() ?? "";
  if (!hostname || LOCAL_HOSTS.has(hostname)) return;

  const target = win as AnalyticsWindow;
  const ga4Id = readMeta(doc, "anteroom-ga4-id", GA4_ID_RE);
  if (ga4Id && !doc.querySelector('script[data-anteroom-analytics="ga4"]')) {
    const dataLayer = (target.dataLayer = target.dataLayer ?? []);
    if (!target.gtag) {
      // gtag.js expects native Arguments objects in dataLayer, not plain Arrays.
      target.gtag = function gtag() {
        // eslint-disable-next-line prefer-rest-params
        dataLayer.push(arguments);
      };
    }
    target.gtag("js", new Date());
    target.gtag("config", ga4Id);
    appendExternalScript(doc, "ga4", `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(ga4Id)}`);
  }

  const clarityId = readMeta(doc, "anteroom-clarity-id", CLARITY_ID_RE);
  if (clarityId && !doc.querySelector('script[data-anteroom-analytics="clarity"]')) {
    if (!target.clarity) {
      const queueFn: ClarityQueueFn = (...args: unknown[]) => {
        (queueFn.q = queueFn.q ?? []).push(args);
      };
      queueFn.q = [];
      target.clarity = queueFn;
    }
    appendExternalScript(doc, "clarity", `https://www.clarity.ms/tag/${encodeURIComponent(clarityId)}`);
  }
}
