import { ChevronRightIcon, HistoryIcon } from "lucide-react";
import type { DelistMarketplace, MarketplaceHistoryEvent, MarketplaceHistoryEventType } from "../api/marketplaceListings";
import { marketplaceName } from "./marketplaceNames";
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from "./ui/collapsible";

const HISTORY_DATE_TIME = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
  year: "numeric",
  hour: "numeric",
  minute: "2-digit",
});

const EVENT_LABELS: Record<MarketplaceHistoryEventType, string> = {
  listed: "Listed",
  delisted: "Delisted",
  relisted: "Relisted",
  sold: "Sold",
  already_gone: "Already gone",
  marked_not_listed: "Marked not listed",
};

export function historyEventLabel(type: MarketplaceHistoryEventType): string {
  return EVENT_LABELS[type] ?? "Updated";
}

export function formatHistoryTimestamp(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return HISTORY_DATE_TIME.format(parsed);
}

export function formatHistoryPrice(price: number): string {
  return `$${price.toLocaleString("en-US", {
    minimumFractionDigits: price % 1 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  })}`;
}

export function MarketplaceHistory({
  marketplace,
  events,
}: {
  marketplace: DelistMarketplace;
  events: readonly MarketplaceHistoryEvent[];
}) {
  if (!events.length) return null;
  const name = marketplaceName(marketplace);
  const latest = events[0];
  const latestLabel = historyEventLabel(latest.type);
  const latestWhen = formatHistoryTimestamp(latest.at);
  const latestPrice = latest.price != null && Number.isFinite(latest.price)
    ? formatHistoryPrice(latest.price)
    : null;

  if (events.length === 1) {
    return (
      <div
        data-marketplace-history={marketplace}
        className="flex flex-wrap items-center gap-1.5 border-t border-border/60 pt-2 text-xs text-muted-foreground tabular-nums"
      >
        <HistoryIcon aria-hidden className="size-3.5 shrink-0" />
        <span className="font-medium text-foreground">{latestLabel}</span>
        <time dateTime={latest.at}>{latestWhen}</time>
        {latestPrice && <span>· {latestPrice}</span>}
      </div>
    );
  }

  return (
    <div data-marketplace-history={marketplace} className="border-t border-border/60 pt-1.5 text-xs">
      <Collapsible key={marketplace} defaultOpen={false}>
        <CollapsibleTrigger className="group flex min-h-7 w-full items-center gap-1.5 rounded-sm text-start text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring max-[900px]:min-h-11">
          <ChevronRightIcon aria-hidden className="size-3.5 shrink-0 transition-transform group-aria-expanded:rotate-90" />
          <span className="font-medium text-foreground">{latestLabel}</span>
          <time dateTime={latest.at} className="tabular-nums">{latestWhen}</time>
          <span className="ms-auto shrink-0 tabular-nums text-muted-foreground">
            History ({events.length})
          </span>
        </CollapsibleTrigger>
        <CollapsiblePanel animate={false} className="mt-1.5 ps-5">
          <ol aria-label={`${name} listing history`} className="flex flex-col gap-1 border-s border-border/60 ps-3">
            {events.map((event) => (
              <li key={event.id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-xs">
                <span className="flex items-baseline gap-1.5">
                  <span className="font-medium text-foreground">{historyEventLabel(event.type)}</span>
                  {event.price != null && Number.isFinite(event.price) && (
                    <span className="tabular-nums text-muted-foreground">{formatHistoryPrice(event.price)}</span>
                  )}
                </span>
                <time dateTime={event.at} className="tabular-nums text-muted-foreground">
                  {formatHistoryTimestamp(event.at)}
                </time>
              </li>
            ))}
          </ol>
        </CollapsiblePanel>
      </Collapsible>
    </div>
  );
}
