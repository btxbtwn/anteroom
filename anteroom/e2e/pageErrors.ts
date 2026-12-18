// Browser notices that Playwright reports as page errors even though the app
// handles them as benign (see src/api/errorReports.ts and error_reports.py).
const RESIZE_OBSERVER_LOOP = /^ResizeObserver loop (?:completed with undelivered notifications|limit exceeded)\.?$/i;

/** True for a pageerror that is an expected browser message, not an app failure. */
export function isIgnoredPageError(message: string, baseURL: string | undefined): boolean {
  if (RESIZE_OBSERVER_LOOP.test(message.trim())) return true;
  if (!baseURL) return false;
  let host: string;
  try {
    host = new URL(baseURL).host;
  } catch {
    return false;
  }
  // WebKit reports a same-origin API read cut off by a reload or navigation as
  // an access-control failure; a same-origin request cannot fail CORS.
  const cancelledRead = new RegExp(
    `/${host.replace(/\./g, "\\.")}/api/\\S* due to access control checks\\.?$`,
    "i",
  );
  return cancelledRead.test(message);
}
