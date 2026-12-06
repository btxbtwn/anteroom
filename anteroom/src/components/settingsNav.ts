/** T3 Code-style settings categories for Anteroom. */
import type { ImportMarketplace } from "../api/inventoryImport";

export type SettingsSectionId = "general" | "usage" | "listings" | "assistant" | "providers" | "connections" | "notifications" | "agents" | "data" | "logs" | "experimental" | "help";

export type SettingsNavItem = {
  id: SettingsSectionId;
  label: string;
};

export type SettingsSearchItem = {
  id: string;
  title: string;
  section: SettingsSectionId;
  /** Optional row/section id to scroll to after navigation. */
  targetId?: string;
  /** Opens this marketplace's Import screen in Connections instead of scrolling to a row. */
  importMarketplace?: ImportMarketplace;
  searchTerms?: string[];
};

/** Sidebar order follows T3 Code: General first, then what the seller changes most. */
export const SETTINGS_NAV_ITEMS: readonly SettingsNavItem[] = [
  { id: "general", label: "General" },
  { id: "usage", label: "Usage" },
  { id: "listings", label: "Listings" },
  { id: "assistant", label: "Assistant" },
  { id: "providers", label: "Providers" },
  { id: "connections", label: "Connections" },
  { id: "notifications", label: "Notifications" },
  { id: "agents", label: "Agents" },
  { id: "data", label: "Data" },
  { id: "logs", label: "Logs" },
  { id: "experimental", label: "Experimental" },
  { id: "help", label: "Help" },
];

export const SETTINGS_SECTION_LABELS: Readonly<Record<SettingsSectionId, string>> = {
  general: "General",
  usage: "Usage",
  listings: "Listings",
  assistant: "Assistant",
  providers: "Providers",
  connections: "Connections",
  notifications: "Notifications",
  agents: "Agents",
  data: "Data",
  logs: "Logs",
  experimental: "Experimental",
  help: "Help",
};

export const DEFAULT_SETTINGS_SECTION: SettingsSectionId = "general";

/** Sections the web app has; the others need the Mac. */
export const HOSTED_SETTINGS_SECTIONS: readonly SettingsSectionId[] = ["general", "usage", "listings", "providers", "connections", "notifications", "agents", "experimental", "help"];

/** Sections the hosted web app offers; managed AI handles the model automatically so Providers is hidden. */
export function hostedSettingsSections(managedAI = false): readonly SettingsSectionId[] {
  return managedAI ? HOSTED_SETTINGS_SECTIONS.filter((id) => id !== "providers") : HOSTED_SETTINGS_SECTIONS;
}

/** The section to show: on the web, unavailable sections open General (managed AI) or Providers. */
export function settingsSectionFor(section: SettingsSectionId, hosted: boolean, managedAI = false): SettingsSectionId {
  if (!hosted) return section === "usage" ? DEFAULT_SETTINGS_SECTION : section;
  if (hostedSettingsSections(managedAI).includes(section)) return section;
  return managedAI ? DEFAULT_SETTINGS_SECTION : "providers";
}

/** Search entries for settings only the web app has. */
const HOSTED_ONLY_SEARCH_IDS = new Set(["agent-mcp-connections", "listing-quality"]);

/** Poshmark, Mercari and Depop import through the seller's signed-in Chrome. */
const CHROME_IMPORT_MARKETPLACES: ReadonlySet<ImportMarketplace> = new Set(["poshmark", "mercari", "depop"]);

/**
 * Settings search entries available in the current runtime. ``chromeImport``: whether
 * Poshmark, Mercari and Depop can import here (the web needs marketplace sessions for that).
 */
export function settingsSearchItemsFor(hosted: boolean, managedAI = false, chromeImport = true): readonly SettingsSearchItem[] {
  const items = chromeImport ? SETTINGS_SEARCH_ITEMS
    : SETTINGS_SEARCH_ITEMS.filter((item) => !item.importMarketplace || !CHROME_IMPORT_MARKETPLACES.has(item.importMarketplace));
  if (!hosted) return items.filter((item) => !HOSTED_ONLY_SEARCH_IDS.has(item.id) && item.section !== "usage");
  return items.filter(
    (item) =>
      (item.section === "general" && item.id !== "setup-guide") ||
      item.section === "usage" ||
      item.section === "listings" ||
      item.section === "notifications" ||
      item.section === "agents" ||
      item.section === "experimental" ||
      item.section === "help" ||
      (!managedAI && item.section === "providers" && !["chatgpt", "claude", "cursor", "brave"].includes(item.id)) ||
      (item.section === "connections" && (Boolean(item.importMarketplace)
        || ["accounts", "direct-ebay", "ebay-inventory-location", "direct-etsy", "chrome", "after-sale", "recover-orders"].includes(item.id))),
  );
}

export const SETTINGS_SEARCH_ITEMS: readonly SettingsSearchItem[] = [
  { id: "seller-email-alerts", title: "Seller email alerts", section: "notifications", targetId: "seller-email-alerts",
    searchTerms: ["email", "notifications", "sales", "outstanding", "needs attention", "digest", "unsubscribe"] },
  { id: "subscription-plan", title: "Plan & Smart Credits", section: "usage", targetId: "subscription-plan",
    searchTerms: ["plan", "subscription", "tier", "credits", "smart credits", "upgrade", "free", "lister", "starter", "pro", "business"] },
  { id: "managed-usage", title: "Metered usage", section: "usage", targetId: "managed-usage",
    searchTerms: ["cost", "billing", "OpenRouter", "Photoroom"] },
  { id: "listing-quality", title: "Help improve listings", section: "listings", targetId: "listing-quality",
    searchTerms: ["telemetry", "analytics", "privacy", "share", "usage data", "quality"] },
  {
    id: "listing-mode",
    title: "Use Vendoo",
    section: "experimental",
    targetId: "listing-mode",
    searchTerms: ["listing workflow", "experimental"],
  },
  {
    id: "jev-field-review",
    title: "Check draft fields with Jev",
    section: "experimental",
    targetId: "jev-field-review",
    searchTerms: ["verify", "correct", "garment details", "TypeSafe", "OpenRouter"],
  },
  {id:"listing-templates",title:"Saved templates",section:"listings",targetId:"listing-templates",searchTerms:["template","preset","reusable fields","saved defaults"]},
  {
    id: "preferred-name",
    title: "Your name",
    section: "assistant",
    targetId: "preferred-name",
    searchTerms: ["name", "first name", "nickname", "call me", "greeting", "good morning", "good evening", "profile"],
  },
  {
    id: "business-note",
    title: "About your business",
    section: "assistant",
    targetId: "business-note",
    searchTerms: ["assistant", "business", "shop", "goals", "margin", "profit", "note", "keep in mind"],
  },
  {
    id: "assistant-memory",
    title: "What the assistant remembers",
    section: "assistant",
    targetId: "assistant-memory",
    searchTerms: ["assistant", "memory", "memories", "facts", "forget", "remove"],
  },
  {
    id: "similar-items",
    title: "Similar items",
    section: "listings",
    targetId: "similar-items",
    searchTerms: ["duplicate finder", "duplicates", "similar", "merge", "same item", "listed twice"],
  },
  {
    id: "appearance",
    title: "Theme",
    section: "general",
    targetId: "appearance",
    searchTerms: ["appearance", "light mode", "dark mode", "system", "color scheme"],
  },
  {
    id: "listing-names",
    title: "Listing names",
    section: "general",
    targetId: "listing-names",
    searchTerms: ["sku", "sidebar", "rename", "listing title", "name by sku"],
  },
  {
    id: "where-you-list",
    title: "Where you list",
    section: "listings",
    targetId: "where-you-list",
    searchTerms: ["marketplaces", "list to", "ebay", "poshmark", "mercari", "depop", "etsy", "direct", "crosslist"],
  },
  {
    id: "package-dimensions",
    title: "Package dimensions",
    section: "listings",
    targetId: "package-dimensions",
    searchTerms: ["shipping", "box", "length", "width", "height", "size"],
  },
  {
    id: "ships-from-zip",
    title: "Ships from ZIP",
    section: "listings",
    targetId: "ships-from-zip",
    searchTerms: ["zip", "zip code", "ships from", "ship from", "shipping", "shipping location", "inventory location", "item location", "ebay", "mercari", "depop"],
  },
  {
    id: "stock-locations",
    title: "Stock locations",
    section: "listings",
    targetId: "stock-locations",
    searchTerms: ["stock location", "locations", "stock", "where items are", "city", "warehouse", "storage"],
  },
  {
    id: "hidden-fields",
    title: "Always hidden fields",
    section: "listings",
    targetId: "hidden-fields",
    searchTerms: ["exclude", "hide fields"],
  },
  {
    id: "listing-formulas",
    title: "Title and description formulas",
    section: "listings",
    targetId: "listing-formulas",
    searchTerms: ["formula", "title", "description", "template", "flaws", "measurements", "vibe", "material", "fit", "trend"],
  },
  {
    id: "setup-guide",
    title: "Setup guide",
    section: "general",
    targetId: "setup-guide",
    searchTerms: ["tutorial", "onboarding", "first run", "chatgpt", "claude", "mimo", "cursor", "brave"],
  },
  {
    id: "backups",
    title: "Backups",
    section: "data",
    targetId: "backups",
    searchTerms: ["backup", "snapshot", "restore", "lose data", "external drive", "copy", "sqlite"],
  },
  {
    id: "data-folder",
    title: "Data folder",
    section: "data",
    targetId: "data-folder",
    searchTerms: ["backup", "reinstall", "photos", "sqlite", "application support", "preserve"],
  },
  {
    id: "database-maintenance",
    title: "Database",
    section: "data",
    targetId: "database-maintenance",
    searchTerms: ["vacuum", "prune", "job events", "disk space", "table size", "bloat"],
  },
  {
    id: "about-version",
    title: "Version",
    section: "general",
    targetId: "about",
    searchTerms: ["about", "update", "check for updates"],
  },
  {
    id: "whats-new",
    title: "What's new",
    section: "general",
    targetId: "about",
    searchTerms: ["changelog", "release notes", "history", "changes", "what changed"],
  },
  {
    id: "previous-versions",
    title: "Previous versions",
    section: "general",
    targetId: "about",
    searchTerms: ["rollback", "roll back", "downgrade", "older version", "revert", "broken update"],
  },
  {
    id: "listing-ai",
    title: "Listing AI",
    section: "providers",
    targetId: "listing-ai",
    searchTerms: ["chatgpt", "claude", "mimo", "cursor", "provider", "choose", "prefer", "primary", "fallback", "photo analysis", "vision"],
  },
  {
    id: "chatgpt",
    title: "Sign in with ChatGPT",
    section: "providers",
    targetId: "chatgpt",
    searchTerms: ["openai", "codex", "subscription", "sign out", "model", "photo model", "reasoning"],
  },
  {
    id: "claude",
    title: "Sign in with Claude",
    section: "providers",
    targetId: "claude",
    searchTerms: ["anthropic", "claude code", "subscription", "pro", "max", "model", "sign out", "effort"],
  },
  {
    id: "mimo",
    title: "Xiaomi MiMo",
    section: "providers",
    targetId: "mimo",
    searchTerms: ["api key", "fallback", "xiaomi"],
  },
  {
    id: "cursor",
    title: "Cursor",
    section: "providers",
    targetId: "cursor",
    searchTerms: ["cursor", "composer", "api key", "sdk", "model", "reasoning"],
  },
  {
    id: "brave",
    title: "Brave Search",
    section: "providers",
    targetId: "brave",
    searchTerms: ["comps", "sold", "api key", "fallback search"],
  },
  {
    id: "chrome",
    title: "Chrome",
    section: "connections",
    targetId: "connections",
    searchTerms: ["extension", "connect chrome", "browser", "anteroom bridge", "bridge"],
  },
  {
    id: "after-sale",
    title: "After a sale",
    section: "connections",
    targetId: "after-sale",
    searchTerms: ["sold", "sale", "delist", "delist other", "auto-adjust quantity", "quantity", "stock", "sale detection"],
  },
  {
    id: "extension-folder",
    title: "Extension folder",
    section: "connections",
    targetId: "extension-folder",
    searchTerms: ["load unpacked", "chrome extensions", "developer mode"],
  },
  {
    id: "accounts",
    title: "Marketplace accounts",
    section: "connections",
    targetId: "accounts",
    searchTerms: ["marketplaces", "accounts", "depop", "poshmark", "mercari", "ebay", "etsy", "detect sales", "sale detection", "cookie", "sign in"],
  },
  {
    id: "direct-ebay",
    title: "eBay",
    section: "connections",
    targetId: "direct-ebay",
    searchTerms: ["ebay", "sold", "sale", "detect sales", "delist", "connect", "sign in", "notification"],
  },
  {
    id: "direct-etsy",
    title: "Etsy",
    section: "connections",
    targetId: "direct-etsy",
    searchTerms: ["etsy", "sold", "sale", "detect sales", "delist", "connect", "sign in", "notification"],
  },
  ...(["ebay", "etsy", "poshmark", "mercari", "depop"] as const).map((marketplace): SettingsSearchItem => {
    const name = { ebay: "eBay", etsy: "Etsy", poshmark: "Poshmark", mercari: "Mercari", depop: "Depop" }[marketplace];
    return {
      id: `import-${marketplace}`,
      title: `Import from ${name}`,
      section: "connections",
      importMarketplace: marketplace,
      searchTerms: ["import", "bring in", "existing listings", "active listings", "import all", "duplicates", "link listings", marketplace],
    };
  }),
  {
    id: "recover-orders",
    title: "Recover older orders",
    section: "connections",
    targetId: "recover-orders",
    searchTerms: ["order recovery", "missing sales", "missed sale", "older orders", "ebay", "etsy", "refund", "cancellation"],
  },
  {
    id: "agent-cli",
    title: "Connect an agent",
    section: "agents",
    targetId: "agent-remote-mcp",
    searchTerms: ["anteroom", "cli", "command line", "mcp", "remote mcp", "access token", "claude", "chatgpt", "codex", "antigravity", "cursor", "claude desktop", "claude code", "agent", "setup prompt"],
  },
  {
    id: "agent-mcp-connections",
    title: "Connected apps",
    section: "agents",
    targetId: "agent-mcp-connections",
    searchTerms: ["connected apps", "connector", "custom connector", "claude", "chatgpt", "gemini", "sign in", "disconnect"],
  },
  {
    id: "tailscale-https",
    title: "Tailscale HTTPS",
    section: "connections",
    targetId: "tailscale-https",
    searchTerms: ["remote access", "mobile", "phone", "remote", "tailnet", "serve", "network"],
  },
  {
    id: "error-logs",
    title: "Errors",
    section: "logs",
    targetId: "error-logs",
    searchTerms: ["error", "warning", "failed", "problem", "log", "debug", "crash"],
  },
  {
    id: "help",
    title: "How-to guides",
    section: "help",
    targetId: "help",
    searchTerms: ["help", "how to", "guide", "steps", "instructions", "faq"],
  },
  {
    id: "support",
    title: "Support and legal",
    section: "help",
    targetId: "support",
    searchTerms: ["support", "contact", "email", "privacy", "terms", "policy"],
  },
];

function normalize(text: string): string {
  return text.trim().toLowerCase().replace(/\s+/g, " ");
}

export function searchSettings(query: string, items: readonly SettingsSearchItem[] = SETTINGS_SEARCH_ITEMS): SettingsSearchItem[] {
  const needle = normalize(query);
  if (!needle) return [];
  return items.filter((item) => {
    const haystack = [item.title, ...(item.searchTerms || [])].map(normalize).join(" ");
    return haystack.includes(needle) || needle.split(" ").every((part) => haystack.includes(part));
  });
}

export function isSettingsSectionId(value: string): value is SettingsSectionId {
  return SETTINGS_NAV_ITEMS.some((item) => item.id === value);
}
