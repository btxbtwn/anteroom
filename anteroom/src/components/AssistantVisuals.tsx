import { useState } from "react";
import type {
  AssistantBarChartVisual,
  AssistantListingTableVisual,
  AssistantMetricStripVisual,
  AssistantVisualBlock,
  AssistantVisualUnit,
} from "../api/assistant";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

const PREVIEW_ROWS = 8;

/** Format a chart bar value with its unit so exact figures are readable without hover. */
export function formatVisualValue(value: number, unit: AssistantVisualUnit): string {
  const negative = value < 0;
  const abs = Math.abs(value);
  if (unit === "currency") {
    const formatted = Number.isInteger(abs)
      ? abs.toLocaleString("en-US")
      : abs.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return `${negative ? "-" : ""}$${formatted}`;
  }
  if (unit === "percent") {
    const formatted = Number.isInteger(abs) ? String(abs) : abs.toFixed(1);
    return `${negative ? "-" : ""}${formatted}%`;
  }
  if (unit === "days") {
    const formatted = Number.isInteger(abs) ? String(abs) : abs.toFixed(1);
    return `${negative ? "-" : ""}${formatted}d`;
  }
  const formatted = Number.isInteger(abs)
    ? abs.toLocaleString("en-US")
    : abs.toLocaleString("en-US", { maximumFractionDigits: 2 });
  return `${negative ? "-" : ""}${formatted}`;
}

function MetricStripCard({ block }: { block: AssistantMetricStripVisual }) {
  return (
    <section
      className="rounded-xl border border-border/60 bg-card/40 p-4"
      aria-label={block.title || "Key metrics"}
    >
      {block.title ? <h3 className="text-sm font-medium text-foreground">{block.title}</h3> : null}
      <div
        className={cn(
          "grid grid-cols-1 gap-3 sm:grid-cols-2 md:grid-cols-3",
          block.title && "mt-3",
        )}
      >
        {block.metrics.map((metric, index) => (
          <div
            key={`${metric.label}-${index}`}
            className="flex min-w-0 flex-col gap-1 rounded-lg border border-border/50 bg-background/60 p-3"
          >
            <span className="text-xs text-muted-foreground">{metric.label}</span>
            <span className="text-xl font-semibold tracking-tight text-foreground tabular-nums">
              {metric.value}
            </span>
            {metric.change ? (
              <span
                className={cn(
                  "text-xs font-medium tabular-nums",
                  metric.tone === "positive"
                    ? "text-success-foreground"
                    : metric.tone === "negative"
                      ? "text-destructive-foreground"
                      : "text-foreground/80",
                )}
              >
                {metric.change}
              </span>
            ) : null}
            {metric.hint ? <span className="text-xs text-muted-foreground">{metric.hint}</span> : null}
          </div>
        ))}
      </div>
      {block.note ? <p className="mt-3 text-xs text-muted-foreground">{block.note}</p> : null}
    </section>
  );
}

function BarChartCard({ block }: { block: AssistantBarChartVisual }) {
  const peak = Math.max(...block.bars.map((bar) => Math.abs(bar.value)), 0);
  return (
    <section
      className="rounded-xl border border-border/60 bg-card/40 p-4"
      aria-label={block.title || "Comparison chart"}
    >
      {block.title ? <h3 className="text-sm font-medium text-foreground">{block.title}</h3> : null}
      {block.note ? <p className="mt-1 text-xs text-muted-foreground">{block.note}</p> : null}
      <div
        className={cn("flex flex-col gap-2.5", (block.title || block.note) && "mt-3")}
        role="list"
        aria-label={block.title || "Comparison bars"}
      >
        {block.bars.map((bar, index) => {
          const share = peak > 0 ? Math.abs(bar.value) / peak : 0;
          const widthPct = share > 0 ? Math.max(Math.round(share * 100), 2) : 0;
          const negative = bar.value < 0;
          const formatted = formatVisualValue(bar.value, block.unit);
          const summary = bar.detail ? `${bar.label}: ${formatted} (${bar.detail})` : `${bar.label}: ${formatted}`;
          return (
            <div
              key={`${bar.label}-${index}`}
              className="group/bar flex flex-col gap-1 rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring"
              role="listitem"
              tabIndex={0}
              aria-label={summary}
              title={summary}
            >
              <div className="flex items-baseline justify-between gap-3 text-xs">
                <div className="min-w-0 truncate text-foreground">
                  {bar.listing_id ? (
                    <a
                      href={`#listing-${bar.listing_id}`}
                      className="font-medium underline decoration-border underline-offset-4 hover:decoration-foreground"
                    >
                      {bar.label}
                    </a>
                  ) : (
                    <span className="font-medium">{bar.label}</span>
                  )}
                  {bar.detail ? (
                    <span className="ml-2 text-muted-foreground">{bar.detail}</span>
                  ) : null}
                </div>
                <span
                  className={cn(
                    "shrink-0 font-medium tabular-nums",
                    negative ? "text-destructive-foreground" : "text-foreground",
                  )}
                >
                  {formatted}
                </span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-sm bg-muted/60" aria-hidden="true">
                <div
                  className={cn(
                    "h-full rounded-sm transition-colors",
                    negative
                      ? "bg-destructive/70 group-hover/bar:bg-destructive"
                      : "bg-primary/70 group-hover/bar:bg-primary",
                  )}
                  style={{ width: `${widthPct}%` }}
                />
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function ListingTableCard({ block }: { block: AssistantListingTableVisual }) {
  const [showAll, setShowAll] = useState(false);
  const visibleRows = showAll ? block.rows : block.rows.slice(0, PREVIEW_ROWS);
  const hiddenCount = block.rows.length - visibleRows.length;

  return (
    <section
      className="overflow-hidden rounded-xl border border-border/60 bg-card/40"
      aria-label={block.title || "Listings table"}
    >
      {block.title || block.note ? (
        <div className="px-4 pt-3.5 pb-2">
          {block.title ? <h3 className="text-sm font-medium text-foreground">{block.title}</h3> : null}
          {block.note ? <p className="mt-0.5 text-xs text-muted-foreground">{block.note}</p> : null}
        </div>
      ) : null}
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left text-xs">
          <thead>
            <tr className="border-t border-border/50 text-muted-foreground first:border-t-0">
              {block.columns.map((column, colIndex) => (
                <th
                  key={`${column}-${colIndex}`}
                  scope="col"
                  className={cn(
                    "px-4 py-2 font-medium whitespace-nowrap",
                    colIndex > 0 && "text-right",
                  )}
                >
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visibleRows.map((row, rowIndex) => (
              <tr
                key={`${row.listing_id ?? "row"}-${rowIndex}`}
                className="border-t border-border/50 transition-colors hover:bg-accent/50"
              >
                {row.cells.map((cell, cellIndex) => (
                  <td
                    key={cellIndex}
                    className={cn(
                      "px-4 py-2.5 text-foreground",
                      cellIndex === 0 ? "max-w-64 truncate" : "text-right whitespace-nowrap tabular-nums",
                    )}
                  >
                    {cellIndex === 0 && row.listing_id ? (
                      <a
                        href={`#listing-${row.listing_id}`}
                        className="font-medium underline decoration-border underline-offset-4 hover:decoration-foreground"
                      >
                        {cell || "Open listing"}
                      </a>
                    ) : (
                      cell || "—"
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {hiddenCount > 0 || (showAll && block.rows.length > PREVIEW_ROWS) ? (
        <div className="border-t border-border/50 px-3 py-2">
          <Button
            type="button"
            variant="ghost"
            size="xs"
            onClick={() => setShowAll((prev) => !prev)}
          >
            {showAll ? "Show fewer" : `Show all ${block.rows.length}`}
          </Button>
        </div>
      ) : null}
    </section>
  );
}

/**
 * Read-only structured visual blocks attached to a business assistant answer.
 * Links to listings reuse `#listing-<id>` so AssistantPage opens them in place.
 */
export function AssistantVisuals({ blocks }: { blocks: AssistantVisualBlock[] }) {
  if (!blocks.length) return null;
  return (
    <div className="mt-3 flex flex-col gap-3">
      {blocks.map((block, index) => {
        if (block.type === "metric_strip") {
          return <MetricStripCard key={`metric-${index}`} block={block} />;
        }
        if (block.type === "bar_chart") {
          return <BarChartCard key={`bar-${index}`} block={block} />;
        }
        if (block.type === "listing_table") {
          return <ListingTableCard key={`table-${index}`} block={block} />;
        }
        return null;
      })}
    </div>
  );
}
