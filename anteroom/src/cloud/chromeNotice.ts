/** What the Connect Anteroom Bridge button and its panel say for each Bridge state. */
import { CHROME_WEB_STORE_URL } from "../api/chromeBridge";
import type { CloudConnection } from "../api/cloudExtension";

export interface ChromeNoticeAction { label: string; href: string }
export interface ChromeNotice { button: string; message: string[]; action?: ChromeNoticeAction }

/** Returns true when the current browser cannot run desktop Chrome extensions (Safari, Firefox, or mobile). */
export function isUnsupportedBridgeBrowser(
  userAgent: string = typeof navigator !== "undefined" ? navigator.userAgent : "",
): boolean {
  if (!userAgent) return false;
  if (/iPhone|iPad|iPod|Android|Mobile/i.test(userAgent)) return true;
  if (/Firefox\//i.test(userAgent)) return true;
  if (/Safari\//i.test(userAgent) && !/Chrome\/|Chromium\/|Edg\/|OPR\/|CriOS\/|FxiOS\//i.test(userAgent)) return true;
  return false;
}

/** `attempted` is true once the seller has pressed Connect Anteroom Bridge on this page. */
export function chromeNotice(
  connection: CloudConnection | null,
  attempted: boolean,
  userAgent?: string,
): ChromeNotice {
  const version = connection?.extensionVersion ? `Anteroom Bridge ${connection.extensionVersion}` : "Anteroom Bridge";
  if (connection?.ok && connection.state === "connected") {
    if (!connection.supportedActions?.includes("marketplace.actions")) {
      return {
        button: "Update Bridge",
        message: [
          `${version} is out of date and can’t list, update or delist from the web.`,
          "Update Anteroom Bridge from the Chrome Web Store, then reload this page.",
        ],
        action: { label: "Open Chrome Web Store", href: CHROME_WEB_STORE_URL },
      };
    }
    return { button: "Chrome connected", message: [`This account stays connected in Chrome until you disconnect or sign out. ${version}.`,
      "Keep an Anteroom tab open in Chrome for marketplace reads and actions."] };
  }
  if (connection?.ok && connection.state === "pending") {
    return { button: "Approve in Chrome…", message: ["Choose Connect browser in the Anteroom Bridge window. Keep this page open."] };
  }
  if (connection?.ok && attempted) {
    return { button: "Connect Anteroom Bridge", message: ["Chrome didn’t approve the connection. Choose Connect Anteroom Bridge to try again."] };
  }
  if (isUnsupportedBridgeBrowser(userAgent)) {
    return {
      button: "Connect Anteroom Bridge",
      message: [
        "Open myanteroom.com in desktop Google Chrome to connect Poshmark, Mercari, and Depop.",
        "eBay and Etsy connect directly in any browser.",
      ],
    };
  }
  return {
    button: "Connect Anteroom Bridge",
    message: [
      "Anteroom Bridge isn’t answering in this Chrome profile.",
      "Install Anteroom Bridge from the Chrome Web Store, reload this page, and choose Connect Anteroom Bridge. If it’s already installed, switch to the Chrome profile where you installed it.",
    ],
    action: { label: "Install from Chrome Web Store", href: CHROME_WEB_STORE_URL },
  };
}
