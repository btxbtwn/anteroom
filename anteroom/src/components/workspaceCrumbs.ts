/** What the titlebar breadcrumb reads, T3 Code style: where you are, then what is open. */
export type WorkspaceCrumbs = {
  context: string;
  /** `null` when nothing is open — the breadcrumb then stops at the context. */
  title: string | null;
};

const LISTINGS_CRUMB = "Inventory";

export type WorkspaceView = "home" | "listings" | "inventory" | "settings" | "analytics" | "assistant" | "automations";

export function workspaceCrumbs(
  view: WorkspaceView,
  settingsLabel: string,
  listing: { title?: string | null } | null | undefined,
  detail?: string | null,
): WorkspaceCrumbs {
  if (view === "home") return { context: "Today", title: null };
  if (view === "automations") return { context: "Automations", title: null };
  if (view === "inventory") return { context: LISTINGS_CRUMB, title: null };
  if (view === "settings") {
    return { context: "Settings", title: settingsLabel.trim() || null };
  }
  if (view === "analytics") {
    return { context: "Analytics", title: null };
  }
  if (view === "assistant") {
    const title = String(detail || "").trim();
    return { context: "Assistant", title: title && title !== "New thread" ? title : null };
  }
  if (!listing) return { context: LISTINGS_CRUMB, title: null };
  return { context: LISTINGS_CRUMB, title: String(listing.title || "").trim() || "Untitled listing" };
}
