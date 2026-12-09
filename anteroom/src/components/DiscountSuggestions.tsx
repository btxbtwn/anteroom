import { memo, useState } from "react";
import type { AnalyticsStaleListing } from "../api/types";
import { formatDays, formatMoney } from "./analyticsFormat";
import { Button } from "./ui/button";
import { EmptyRow, ListRow, PageSection, RowList } from "./WorkspacePage";

const INITIAL_VISIBLE = 25;
const PAGE_INCREMENT = 50;

/**
 * Listings past the seller's stale threshold with no sale: the ones to cut past the everyday 25% in
 * the next sale event, as deep as their cost after fees allows.
 */
export const DiscountSuggestions = memo(function DiscountSuggestions({
  listings,
  staleDays = 60,
  onOpenListing,
}: {
  listings: AnalyticsStaleListing[];
  staleDays?: number;
  onOpenListing: (id: string) => void;
}) {
  const [visibleCount, setVisibleCount] = useState(INITIAL_VISIBLE);
  const shown = listings.length > visibleCount ? listings.slice(0, visibleCount) : listings;
  const remaining = listings.length - shown.length;
  return (
    <PageSection
      aria-label="Discount deeper"
      title="Discount deeper"
      description={<>
        Active listings up {staleDays} days or more, oldest first. Give these 35–40% off in the next sale instead of 25%, as deep
        as still covers what the item cost after 20% fees. Items with no cost recorded get 35%.
      </>}
    >
      {listings.length === 0 ? (
        <EmptyRow>Nothing has been listed {staleDays} days without selling.</EmptyRow>
      ) : (
        <RowList>
          {shown.map((listing) => (
            <ListRow
              key={listing.conversation_id}
              title={listing.title}
              meta={<>
                {formatDays(listing.days_listed)} · {formatMoney(listing.price)}
                {listing.lowest_price != null ? ` · lowest ${formatMoney(listing.lowest_price)}` : ""}
              </>}
              value={listing.discount_percent == null || listing.sale_price == null
                ? "Keep full price"
                : `${listing.discount_percent}% off → ${formatMoney(listing.sale_price)}`}
              onClick={() => onOpenListing(listing.conversation_id)}
            />
          ))}
          {remaining > 0 ? (
            <li className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-xs text-muted-foreground">
              <span className="tabular-nums">Showing {shown.length} of {listings.length}</span>
              <span className="flex items-center gap-1">
                <Button size="sm" variant="ghost" onClick={() => setVisibleCount((count) => count + PAGE_INCREMENT)}>
                  Show {Math.min(PAGE_INCREMENT, remaining)} more
                </Button>
                {remaining > PAGE_INCREMENT ? (
                  <Button size="sm" variant="ghost" onClick={() => setVisibleCount(listings.length)}>
                    Show all
                  </Button>
                ) : null}
              </span>
            </li>
          ) : null}
        </RowList>
      )}
    </PageSection>
  );
});
