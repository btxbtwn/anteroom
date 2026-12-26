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

/** True when the chip means the item is up on that marketplace, including sold. */
export function statusIsListed(status?: string): boolean {
  return ["SOLD", "SHIPPED", "LISTED", "LIVE", "ACTIVE", "PUBLISHED"].includes((status || "").toUpperCase());
}
