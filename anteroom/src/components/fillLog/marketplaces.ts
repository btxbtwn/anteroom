const MARKETPLACE_LABELS: Record<string, string> = {
  general: "General",
  ebay: "eBay",
  etsy: "Etsy",
  poshmark: "Poshmark",
  mercari: "Mercari",
  depop: "Depop",
  facebook: "Facebook",
  shopify: "Shopify",
  whatnot: "Whatnot",
  vestiaire: "Vestiaire",
  kidizen: "Kidizen",
};

export function marketplaceLabel(id: string): string {
  return MARKETPLACE_LABELS[id] || id.charAt(0).toUpperCase() + id.slice(1);
}

/** How far along a marketplace listing is. A live listing outranks a nav label that still says not listed. */
function statusRank(status?: string): number {
  const key = (status || "").toUpperCase();
  if (key === "SOLD" || key === "SHIPPED") return 5;
  if (key === "LISTED" || key === "LIVE" || key === "ACTIVE" || key === "PUBLISHED") return 4;
  if (key === "LISTING" || key === "PENDING" || key === "DELISTING") return 3;
  if (!key) return 0;
  if (key === "NOT LISTED" || key === "DRAFT" || key === "INCOMPLETE" || key === "IDLE") return 1;
  return 2;
}

/** True when the chip means the item is up on that marketplace, including sold. */
export function statusIsListed(status?: string): boolean {
  return statusRank(status) >= 4;
}
