import { SalesLedger } from "./SalesLedger";
import { AccountingChoice, BusinessExpenses, expenseMoney, type AccountingMode } from "./BusinessExpenses";
import { TaxReportView } from "./TaxReportView";
import { WorkspaceTabs } from "./WorkspaceTabs";
import { usePageActive } from "../app/pageActive";
import { memo, useMemo, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRightIcon, RefreshCwIcon } from "lucide-react";
import { api } from "../api/client";
import { browserTimeZone } from "../api/home";
import { inventoryAnalyticsQuery, shiftIsoDay } from "../api/pageQueries";
import type { AnalyticsGroup, AnalyticsLabelGroup, AnalyticsLabelPool, AnalyticsRange, InventoryAnalytics } from "../api/types";
import { formatPoolAmount } from "./labelCosts";
import { labelDotClass } from "../labelColors";
import { cn } from "../lib/utils";
import {
  ANALYTICS_RANGES, compactMoney, compareChange, dayRange, daysHint, formatChange, formatCurrency, formatDays,
  profitHint, revenueHint, SELL_THROUGH_HINT,
} from "./analyticsFormat";
import { marketplaceName } from "./marketplaceNames";
import { Stat, StatGrid } from "./AnalyticsStat";
import { DiscountSuggestions } from "./DiscountSuggestions";
import { EtsyNotAllowed } from "./EtsyNotAllowed";
import { Input } from "./ui/input";
import { Button } from "./ui/button";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { GlassLens } from "./liquid-glass/glass-lens";
import {
  EmptyRow,
  ListRow,
  PageError,
  PageHeader,
  PageNote,
  PageSection,
  PageSkeleton,
  Panel,
  RowList,
  WorkspacePage,
} from "./WorkspacePage";

const PERIODS: { id: AnalyticsRange; label: string }[] = [
  ...ANALYTICS_RANGES,
  { id: "custom", label: "Custom" },
];

interface Props {
  onOpenListing: (id: string) => void;
}

export function AnalyticsPage({ onOpenListing }: Props) {
  const [view, setView] = useState(() =>
    typeof window !== "undefined" && new URLSearchParams(window.location.search).has("oauth_state_id")
      ? "Expenses" : "Sales records",
  );
  const [mode, setMode] = useState<AccountingMode>("accrual");
  return <WorkspacePage width="expanded"><h1 className="sr-only">Analytics</h1><WorkspaceTabs label="Analytics views" main items={["Sales records", "Inventory analytics", "Expenses", "Profit & loss", "Tax"]} value={view} onChange={setView}>
    {view === "Sales records"
      ? <SalesLedger onOpenListing={onOpenListing} />
      : view === "Inventory analytics" ? <InventoryAnalyticsView onOpenListing={onOpenListing} mode={mode} setMode={setMode} />
        : view === "Tax" ? <TaxReportView />
          : <BusinessExpenses key={view} report={view === "Profit & loss"} mode={mode} setMode={setMode} />}
  </WorkspaceTabs></WorkspacePage>;
}

export function InventoryAnalyticsView({ onOpenListing, mode = "accrual", setMode }: Props & {
  mode?: AccountingMode;
  setMode?: (mode: AccountingMode) => void;
}) {
  const [range, setRange] = useState<AnalyticsRange>("12m");
  const [customStart, setCustomStart] = useState(() => isoDay(addDays(new Date(), -29)));
  const [customEnd, setCustomEnd] = useState(() => isoDay(new Date()));
  const timezone = useMemo(() => browserTimeZone(), []);
  const queryClient = useQueryClient();
  const pageActive = usePageActive();
  const custom = range === "custom";
  const customValid = customStart !== "" && customEnd !== "" && customStart <= customEnd;
  const query = useQuery({
    ...inventoryAnalyticsQuery(range, custom ? { start: customStart, end: customEnd } : undefined, timezone),
    placeholderData: keepPreviousData,
    enabled: pageActive && (!custom || customValid),
    refetchOnWindowFocus: pageActive,
  });
  const data = query.data;
  const heading = data?.range === "custom"
    ? customHeading(customStart, customEnd)
    : ANALYTICS_RANGES.find((item) => item.id === (data?.range ?? range))?.heading ?? "Sales";

  return (
    <>
      <PageHeader>
        {data ? <InventoryStrip inventory={data.inventory} /> : null}
        <div className="flex flex-wrap items-center gap-2">
          <Select value={range} onValueChange={value => { if (value) setRange(value as AnalyticsRange); }}>
            <SelectTrigger aria-label="Sales period" className="w-44"><SelectValue>{PERIODS.find(item => item.id === range)?.label}</SelectValue></SelectTrigger>
            <SelectPopup>{PERIODS.map(item => <SelectItem key={item.id} value={item.id}>{item.label}</SelectItem>)}</SelectPopup>
          </Select>
          {setMode && <AccountingChoice mode={mode} setMode={setMode} />}
          <Button size="icon-sm" variant="ghost" aria-label="Refresh analytics" title="Refresh analytics"
            disabled={query.isFetching || (custom && !customValid)} onClick={() => {
              void query.refetch();
              void queryClient.invalidateQueries({ queryKey: ["profit-and-loss"] });
            }}>
            <RefreshCwIcon aria-hidden className={cn(query.isFetching && "animate-spin")} />
          </Button>
          {query.isFetching && data ? <span className="sr-only" role="status">Updating analytics…</span> : null}
          {data ? <a href="#inventory-today" className="ml-auto text-xs font-medium text-muted-foreground underline-offset-4 hover:text-foreground hover:underline">Review inventory today</a> : null}
        </div>
        {custom ? (
          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            <label className="block space-y-1">
              <span className="block">From</span>
              <Input
                size="compact"
                type="date"
                className="w-auto"
                value={customStart}
                max={customEnd || undefined}
                onChange={(event) => setCustomStart(event.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="block">To</span>
              <Input
                size="compact"
                type="date"
                className="w-auto"
                value={customEnd}
                min={customStart || undefined}
                onChange={(event) => setCustomEnd(event.target.value)}
              />
            </label>
            {!customValid ? <span>Pick a start date on or before the end date.</span> : null}
          </div>
        ) : null}
      </PageHeader>

      {query.isLoading && !data ? <PageSkeleton label="Loading analytics…" /> : null}
      {query.isError ? <PageError message={(query.error as Error).message || "Could not load analytics."} /> : null}

      {data && (!custom || customValid) ? (
        <>
          <PageSection aria-label={heading} title={heading}>
            <SalesStats data={data} accountingMode={setMode ? mode : undefined} />
            {data.previous ? <PageNote>Compared with {dayRange(data.previous.start, previousEnd(data.previous.end))}.</PageNote> : null}
            {data.undated_sales > 0 ? (
              <PageNote>
                {data.undated_sales === 1
                  ? `1 sale has no date and ${data.range === "all" ? "isn't charted" : "only counts in All time"}.`
                  : `${data.undated_sales} sales have no date and ${data.range === "all" ? "aren't charted" : "only count in All time"}.`}
              </PageNote>
            ) : null}
            {data.periods_truncated ? <PageNote>The chart shows the latest 18 months.</PageNote> : null}
            <SalesChart periods={data.periods} />
          </PageSection>


          <SalesBreakdownsSection
            marketplaces={data.marketplaces}
            categories={data.categories}
            brands={data.brands}
            labels={data.labels}
          />

          {data.label_pools && data.label_pools.length > 0 ? <LabelPoolsSection pools={data.label_pools} /> : null}

          <PriceTiers tiers={data.price_tiers} />

          <PageSection
            id="inventory-today"
            className="scroll-mt-4"
            aria-label="Inventory today"
            title="Inventory today"
            description="Current active listings, across all sales periods."
          >
            <StatGrid className="grid-cols-2">
              <Stat label="Active listings" value={String(data.inventory.active)} />
              <Stat label="Asking value" value={formatCurrency(data.inventory.asking_value)} hint="Total asking prices; potential revenue" />
              <Stat label="Recorded inventory cost" value={data.inventory.cost_known ? formatCurrency(data.inventory.cost_value) : "—"} hint={`Cost recorded on ${data.inventory.cost_known} of ${data.inventory.active} active listings`} />
              <Stat label="Listed 90+ days" value={String(data.inventory.stale_count)} hint={`${formatCurrency(data.inventory.stale_value)} at asking prices`} />
            </StatGrid>
            {data.inventory.undated_count > 0 ? <PageNote>{data.inventory.undated_count} active {data.inventory.undated_count === 1 ? "listing has" : "listings have"} no list date and cannot be aged.</PageNote> : null}
          </PageSection>

          <DiscountSuggestions listings={data.stale} staleDays={data.stale_days} onOpenListing={onOpenListing} />

          <PageSection
            aria-label="Active listings"
            title="Current inventory by age"
            description="All active listings, regardless of the sales period. Open an age group to review its listings."
          >
            {data.aging.length === 0 ? (
              <EmptyRow>No active listings.</EmptyRow>
            ) : (
              <Panel>
                {data.aging.map((row) => (
                  <AgeBucketDetails key={row.label} row={row} onOpenListing={onOpenListing} />
                ))}
              </Panel>
            )}
          </PageSection>

          <EtsyNotAllowed onOpenListing={onOpenListing} />

          <PageSection
            aria-label="Oldest active listings"
            title="Review your oldest listings"
            description="Up to 8 listings that have been active for 90+ days. Open one to review its price, photos, or details."
          >
            {data.oldest.length === 0 ? <EmptyRow>No active listings with a recorded list date are 90+ days old.</EmptyRow> : (
              <RowList>
                {data.oldest.map((item) => (
                  <ListRow
                    key={item.conversation_id}
                    title={item.title}
                    meta={`${formatDays(item.days_listed)} listed`}
                    value={formatCurrency(item.price)}
                    onClick={() => onOpenListing(item.conversation_id)}
                  />
                ))}
              </RowList>
            )}
          </PageSection>

          <PageSection aria-label="Recent sales" title="Recent sales">
            {data.recent.length === 0 ? (
              <EmptyRow>No sales in this period.</EmptyRow>
            ) : (
              <RowList>
                {data.recent.map((sale) => (
                  <ListRow
                    key={sale.conversation_id}
                    title={sale.title}
                    meta={<>
                      {marketplaceName(sale.marketplace)}
                      {sale.sold_at ? ` · ${formatSold(sale.sold_at)}` : ""}
                      {sale.days_listed != null ? ` · ${formatDays(sale.days_listed)}` : ""}
                      {sale.event ? ` · ${sale.event}` : ""}
                    </>}
                    value={sale.price == null ? "Price unknown" : formatCurrency(sale.price)}
                    valueHint={sale.profit == null ? "Profit unavailable" : `${formatCurrency(sale.profit)} profit`}
                    onClick={() => onOpenListing(sale.conversation_id)}
                  />
                ))}
              </RowList>
            )}
          </PageSection>
        </>
      ) : null}
    </>
  );
}

function InventoryStrip({ inventory }: { inventory: InventoryAnalytics["inventory"] }) {
  const parts = [
    `${inventory.active} active`,
    `${formatCurrency(inventory.asking_value)} asking`,
  ];
  if (inventory.draft) parts.push(`${inventory.draft} draft${inventory.draft === 1 ? "" : "s"}`);
  if (inventory.sold) parts.push(`${inventory.sold} sold`);
  if (inventory.failed) parts.push(`${inventory.failed} failed`);
  if (inventory.working) parts.push(`${inventory.working} in progress`);
  return <p className="text-xs text-muted-foreground tabular-nums">Current inventory: {parts.join(" · ")}</p>;
}

/** Same names, order and wording as the figures on Sales records. */
function SalesStats({ data, accountingMode }: { data: InventoryAnalytics; accountingMode?: AccountingMode }) {
  const pageActive = usePageActive();
  const sales = data.sales;
  const previous = data.previous?.sales ?? null;
  const unitsSold = data.units_sold ?? sales.count;
  const reportStart = data.window_start ? utcIsoDay(data.window_start) : "1970-01-01";
  const reportEnd = data.window_end ? utcIsoDay(data.window_end) : "";
  const mode = accountingMode ?? "accrual";
  const current = new URLSearchParams({ start: reportStart, end: reportEnd, mode });
  if (data.window_start) current.set("after", data.window_start);
  if (data.window_end_exclusive) current.set("before", data.window_end_exclusive);
  const reportParams = current.toString();
  const previousParams = data.previous ? new URLSearchParams({
    start: utcIsoDay(data.previous.start),
    end: utcExclusiveEndDay(data.previous.end),
    after: data.previous.start,
    before: data.previous.end,
    mode,
  }).toString() : null;
  const pnl = useQuery({
    queryKey: ["profit-and-loss", reportParams],
    queryFn: ({ signal }) => api.businessExpenses.report(reportParams, signal),
    placeholderData: keepPreviousData,
    enabled: pageActive && Boolean(accountingMode && data.window_end),
    refetchOnWindowFocus: pageActive,
  });
  const previousPnl = useQuery({
    queryKey: ["profit-and-loss", previousParams],
    queryFn: ({ signal }) => api.businessExpenses.report(previousParams ?? "", signal),
    placeholderData: previousParams ? keepPreviousData : undefined,
    enabled: pageActive && Boolean(accountingMode && previousParams),
    refetchOnWindowFocus: pageActive,
  });
  const report = pnl.isError ? undefined : pnl.data;
  const previousReport = !previousParams || previousPnl.isError ? undefined : previousPnl.data;
  return (
    <StatGrid className="grid-cols-2">
      <Stat label="Revenue" value={sales.count > 0 && sales.revenue_known === 0 ? null : formatCurrency(sales.revenue)} hint={revenueHint(sales)}
        change={compareChange(sales, previous, "revenue", sales.revenue, previous?.revenue ?? null, formatCurrency)} />
      {accountingMode && data.window_end ? <>
        {pnl.isError ? <Stat label="Profit" value={null} hint="Could not load profit and loss." /> : null}
        {pnl.isPending || report?.length === 0 ? <Stat label="Profit" value={null} /> : null}
        {report?.map((currency) => {
          const current = currency.lines.find((line) => line.label === "Net Profit")?.amount_cents ?? 0;
          const prior = previousReport?.find((row) => row.currency === currency.currency);
          const priorAmount = prior?.lines.find((line) => line.label === "Net Profit")?.amount_cents
            ?? (previousReport ? 0 : null);
          const format = (value: number) => expenseMoney(value, currency.currency);
          return <Stat key={currency.currency} label={report.length > 1 ? `Profit (${currency.currency})` : "Profit"}
            value={currency.currency === "Unassigned" ? null : format(current)} negative={current < 0}
            hint={currency.incomplete_sales ? `${currency.incomplete_sales} sales have incomplete figures` : undefined}
            change={priorAmount == null || currency.incomplete_sales || prior?.incomplete_sales
              ? undefined : formatChange(current, priorAmount, format)} />;
        })}
      </> : <Stat
        label="Profit"
        value={sales.profit == null ? null : formatCurrency(sales.profit)}
        negative={sales.profit != null && sales.profit < 0}
        hint={profitHint(sales)}
        change={compareChange(sales, previous, "profit", sales.profit, previous?.profit ?? null, formatCurrency)}
      />}
      {data.units_listed != null && <Stat label="Units listed" value={String(data.units_listed)}
        change={data.previous?.units_listed != null ? formatChange(data.units_listed, data.previous.units_listed, String) : undefined} />}
      <Stat
        label={data.units_sold == null ? "Items sold" : "Units sold"}
        value={String(unitsSold)}
        change={previous ? formatChange(unitsSold, data.previous?.units_sold ?? previous.count, String) : undefined}
        hint={sales.average_price == null ? undefined : `${formatCurrency(sales.average_price)} average sale`}
      />
      <Stat
        label="Median days to sell"
        value={sales.median_days == null ? null : formatDays(sales.median_days)}
        hint={daysHint(sales)}
        change={previous && sales.median_days != null && previous.median_days != null
          ? formatChange(sales.median_days, previous.median_days, formatDays) : undefined}
      />
      <Stat label="Sell-through" value={data.sell_through_rate == null ? null : `${data.sell_through_rate}%`} hint={SELL_THROUGH_HINT}
        change={data.sell_through_rate != null && data.previous?.sell_through_rate != null
          ? formatChange(data.sell_through_rate, data.previous.sell_through_rate, (value) => `${Number(value.toFixed(1))} pp`)
          : undefined} />
      <Stat label="Profit margin" value={sales.margin == null ? null : `${sales.margin}%`} hint="Profit ÷ revenue, on sales with a cost"
        negative={sales.margin != null && sales.margin < 0} />
    </StatGrid>
  );
}

/** The API's previous period ends where this one starts; name its last whole calendar day in the timestamp's offset. */
function previousEnd(iso: string): string {
  // Exact midnight in any ISO offset excludes that calendar date.
  if (!/T00:00:00(?:\.0+)?(?:Z|[+-]\d{2}:\d{2})$/.test(iso)) return iso;
  return shiftIsoDay(iso.slice(0, 10), -1);
}

/** UTC YYYY-MM-DD matching ``after.astimezone(UTC).date()`` on the P&L route. */
function utcIsoDay(iso: string): string {
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? iso.slice(0, 10) : new Date(parsed).toISOString().slice(0, 10);
}

/** UTC YYYY-MM-DD matching ``(before - 1us).astimezone(UTC).date()`` on the P&L route. */
function utcExclusiveEndDay(iso: string): string {
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? previousEnd(iso).slice(0, 10) : new Date(parsed - 1).toISOString().slice(0, 10);
}

type ChartMetric = "revenue" | "count" | "profit";

function SalesChart({ periods }: { periods: InventoryAnalytics["periods"] }) {
  const [metric, setMetric] = useState<ChartMetric>("revenue");
  const peak = Math.max(...periods.map((period) => Math.abs(period[metric] ?? 0)), 0);
  const hasLoss = periods.some((period) => (period[metric] ?? 0) < 0);
  const baseline = hasLoss ? 110 : 0;
  const available = hasLoss ? 110 : 220;
  const metricName = metric === "count" ? "Items sold" : metric === "profit" ? "Profit" : "Revenue";
  const peakCount = Math.max(...periods.map((period) => period.count), 0);
  if (periods.length === 0 || peakCount === 0) {
    return <EmptyRow>No dated sales in this period.</EmptyRow>;
  }
  return (
    <Panel divided={false} className="flex flex-col gap-4 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span className="text-xs text-muted-foreground">{metricName} over time</span>
        <div
          data-glass-host
          role="group"
          aria-label="Chart metric"
          className="relative isolate inline-flex gap-0.5 rounded-[var(--control-radius)] bg-muted p-0.5 ring-1 ring-border ring-inset"
        >
          <GlassLens value={metric} />
          {(["revenue", "count", "profit"] as const).map((value) => {
            const selected = metric === value;
            return (
              <button
                key={value}
                type="button"
                data-glass-option
                aria-pressed={selected}
                className="relative flex h-7 cursor-pointer items-center justify-center rounded-md px-2.5 text-xs font-medium text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset aria-pressed:text-foreground"
                onClick={() => setMetric(value)}
              >
                {selected ? (
                  <span
                    data-glass-highlight
                    aria-hidden="true"
                    className="pointer-events-none absolute inset-0 rounded-md bg-background shadow-xs/5 [[data-glass-moving]_&]:opacity-0"
                  />
                ) : null}
                <span className="relative z-20 whitespace-nowrap">
                  {value === "revenue" ? "Revenue" : value === "profit" ? "Profit" : "Items sold"}
                </span>
              </button>
            );
          })}
        </div>
      </div>
      {metric === "profit" ? <PageNote>Counts sales with a recorded cost; losses go below the line.</PageNote> : null}
      <div className="flex items-end gap-1 overflow-x-auto pb-1" role="list" aria-label={`${metricName} over time`}>
        {periods.map((period, index) => {
          const value = period[metric];
          const share = peak > 0 ? Math.abs(value ?? 0) / peak : 0;
          const height = share > 0 ? Math.max(Math.round(share * available), 2) : 0;
          const negative = (value ?? 0) < 0;
          const detail = `${period.label}: ${formatCurrency(period.revenue)}, ${saleCount(period.count)}, ${period.profit == null ? "profit unavailable" : `${formatCurrency(period.profit)} profit`}. Cost on ${period.profit_known} of ${period.count}; fees on ${period.fees_known} of ${period.profit_known}.`;
          return (
            <div
              key={`${period.label}-${index}`}
              className="group/bar flex min-w-9 flex-1 flex-col items-center gap-1.5 rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring"
              role="listitem"
              tabIndex={0}
              aria-label={detail}
              title={detail}
            >
              <span className="text-2xs text-muted-foreground tabular-nums" aria-hidden="true">
                {value == null ? "—" : metric === "count" ? value : compactMoney(value)}
              </span>
              <div className="relative h-[220px] w-full" aria-hidden="true">
                <div className="absolute inset-x-0 border-t border-border" style={{ bottom: baseline }} />
                <div
                  className={cn(
                    "absolute inset-x-1 mx-auto max-w-16 rounded-sm transition-colors",
                    negative ? "bg-destructive/70 group-hover/bar:bg-destructive" : "bg-primary/70 group-hover/bar:bg-primary",
                  )}
                  style={{ height, bottom: negative ? baseline - height : baseline }}
                />
              </div>
              <span className="text-2xs text-muted-foreground">{period.label}</span>
            </div>
          );
        })}
      </div>
    </Panel>
  );
}

type RankMetric = "revenue" | "profit" | "count";
const RANK_METRICS: { value: RankMetric; label: string }[] = [
  { value: "revenue", label: "Revenue" },
  { value: "profit", label: "Profit" },
  { value: "count", label: "Items sold" },
];

const AgeBucketDetails = memo(function AgeBucketDetails({
  row,
  onOpenListing,
}: {
  row: InventoryAnalytics["aging"][number];
  onOpenListing: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="group/age"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="flex cursor-pointer list-none items-center gap-3 px-4 py-2.5 text-sm outline-none transition-colors hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <ChevronRightIcon aria-hidden className="size-3.5 shrink-0 text-muted-foreground transition-transform group-open/age:rotate-90" />
        <span className="min-w-0 flex-1 truncate text-foreground">{row.label}</span>
        <span className="text-xs text-muted-foreground tabular-nums">{row.count} listings</span>
        <span className="w-28 text-right text-foreground tabular-nums">{formatCurrency(row.asking_value)} asking</span>
      </summary>
      {open ? (
        <ul className="divide-y divide-border/50 border-t border-border/50 bg-background/40">
          {row.listings.map((listing) => (
            <ListRow
              key={listing.conversation_id}
              title={listing.title}
              meta={listing.days_listed == null ? "No list date" : formatDays(listing.days_listed)}
              value={formatCurrency(listing.price)}
              onClick={() => onOpenListing(listing.conversation_id)}
            />
          ))}
        </ul>
      ) : null}
    </details>
  );
});

const SalesBreakdownsSection = memo(function SalesBreakdownsSection({
  marketplaces,
  categories,
  brands,
  labels,
}: Pick<InventoryAnalytics, "marketplaces" | "categories" | "brands" | "labels">) {
  const [breakdownSearch, setBreakdownSearch] = useState("");
  const [rankMetric, setRankMetric] = useState<RankMetric>("revenue");
  return (
    <PageSection title="Sales breakdowns" description="Top six of each for this period.">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block space-y-1 text-xs">Search breakdowns<Input type="search" placeholder="Marketplace, category, brand or label" value={breakdownSearch} onChange={event => setBreakdownSearch(event.target.value)} /></label>
        <label className="block space-y-1 text-xs">Rank breakdowns by<Select value={rankMetric} onValueChange={value => { if (value) setRankMetric(value as RankMetric); }}>
          <SelectTrigger aria-label="Rank breakdowns by" className="w-full"><SelectValue>{RANK_METRICS.find(item => item.value === rankMetric)?.label}</SelectValue></SelectTrigger>
          <SelectPopup>{RANK_METRICS.map(item => <SelectItem key={item.value} value={item.value}>{item.label}</SelectItem>)}</SelectPopup>
        </Select></label>
      </div>
      {breakdownSearch ? <Button size="sm" variant="ghost" onClick={() => setBreakdownSearch("")}>Clear breakdown search</Button> : null}
      <div className="grid gap-8 @3xl/page:grid-cols-2 @3xl/page:gap-6">
        <PerformanceList title="Marketplaces" rows={marketplaces} marketplace metric={rankMetric} search={breakdownSearch} />
        <PerformanceList title="Categories" rows={categories} metric={rankMetric} search={breakdownSearch} />
        <PerformanceList title="Brands" rows={brands} metric={rankMetric} search={breakdownSearch} />
        <PerformanceList title="Labels" rows={labels} metric={rankMetric} search={breakdownSearch} />
      </div>
    </PageSection>
  );
});

const PerformanceList = memo(function PerformanceList({ title, rows, marketplace = false, metric, search }: {
  metric: RankMetric;
  search: string;
  title: string;
  rows: (AnalyticsGroup & Partial<Pick<AnalyticsLabelGroup, "color" | "cost_per_item" | "roi">>)[];
  marketplace?: boolean;
}) {
  const ranked = useMemo(() => {
    const needle = search.trim().toLocaleLowerCase();
    const filtered = needle
      ? rows.filter((row) => (marketplace ? marketplaceName(row.id) : row.label).toLocaleLowerCase().includes(needle))
      : rows.slice();
    return filtered.sort((a, b) => {
      const first = a[metric];
      const second = b[metric];
      if (first == null) return second == null ? a.label.localeCompare(b.label) : 1;
      if (second == null) return -1;
      return second - first || a.label.localeCompare(b.label);
    }).slice(0, 6);
  }, [rows, marketplace, metric, search]);
  return (
    <PageSection
      aria-label={title}
      title={title}
    >
      {ranked.length === 0 ? <EmptyRow>{search.trim() ? `No matching ${title.toLowerCase()}. Try another name or clear the search.` : `No ${title.toLowerCase()} recorded on sales in this period.`}</EmptyRow> : (
        <RowList>
          {ranked.map((row) => (
            <ListRow
              key={row.id}
              title={marketplace ? marketplaceName(row.id) : row.color ? (
                <span className="flex items-center gap-1.5">
                  <span aria-hidden className={cn("size-2 shrink-0 rounded-full", labelDotClass(row.color))} />
                  {row.label}
                </span>
              ) : row.label}
              meta={`${saleCount(row.count)}${row.median_days != null ? ` · ${formatDays(row.median_days)} median` : ""}${row.cost_per_item != null ? ` · ${formatCurrency(row.cost_per_item)}/item` : ""}${row.roi != null ? ` · ${Math.round(row.roi * 100)}% ROI` : ""}`}
              value={metric === "count" ? row.count : row[metric] == null ? "—" : formatCurrency(row[metric])}
              valueHint={metric === "profit" ? (row.profit_known === 0 ? "Cost missing" : `Cost on ${row.profit_known}/${row.count} · fees on ${row.fees_known}/${row.profit_known}`) : undefined}
            />
          ))}
        </RowList>
      )}
    </PageSection>
  );
});

function LabelPoolsSection({ pools }: { pools: readonly AnalyticsLabelPool[] }) {
  return (
    <PageSection
      aria-label="Expense-linked labels"
      title="Expense-linked labels"
      description="Inventory purchase expenses pooled by label, with live cost per item and lifetime returns."
    >
      <RowList>
        {pools.map((pool) => {
          const perItem = pool.cost_per_item != null
            ? `${formatPoolAmount(pool.cost_per_item, pool.currency)}/item`
            : pool.item_count > 0 && pool.pooled_units === 0
              ? "all overridden"
              : "no items tagged";
          const roiLabel = pool.roi == null ? "No spend" : `${pool.roi >= 0 ? "+" : ""}${Math.round(pool.roi * 100)}% ROI`;
          return (
            <li key={pool.id} className="space-y-1 px-4 py-2.5 text-sm">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5 font-medium text-foreground">
                    {pool.color ? <span aria-hidden className={cn("size-2 shrink-0 rounded-full", labelDotClass(pool.color))} /> : null}
                    <span className="truncate">{pool.label}</span>
                  </span>
                  <span className="block text-xs text-muted-foreground tabular-nums">
                    {pool.item_count} {pool.item_count === 1 ? "item" : "items"}
                    {pool.total_units !== pool.item_count ? ` (${pool.total_units} units)` : ""} · {perItem} · {formatPoolAmount(pool.spent, pool.currency)} spent · {formatPoolAmount(pool.returned, pool.currency)} returned
                  </span>
                </span>
                <span className="shrink-0 text-right tabular-nums">
                  <span className="block text-foreground">{formatPoolAmount(pool.profit, pool.currency)}</span>
                  <span className="block text-xs text-muted-foreground">{roiLabel}</span>
                </span>
              </div>
              {pool.warnings.map((warning) => (
                <p key={warning} role="status" className="text-xs text-warning-foreground">{warning}</p>
              ))}
            </li>
          );
        })}
      </RowList>
    </PageSection>
  );
}

/** How this period's sales split across price bands, low to high. */
function PriceTiers({ tiers }: { tiers: AnalyticsGroup[] }) {
  const total = tiers.reduce((sum, tier) => sum + tier.count, 0);
  return (
    <PageSection
      aria-label="Sales by price"
      title="Sales by price"
      description={<>
        This period's sales with a recorded price, by what they sold for. A higher average sale means more of them in the
        top two bands, without them taking longer to sell.
      </>}
    >
      {total === 0 ? <EmptyRow>No priced sales in this period.</EmptyRow> : (
        <RowList>
          {tiers.map((tier) => (
            <li key={tier.id} className="flex min-w-0 flex-col gap-2 px-4 py-2.5 text-sm">
              <div className="flex min-w-0 items-center gap-4">
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <span className="truncate text-foreground">{tier.label}</span>
                  <span className="text-xs text-muted-foreground">
                    {saleCount(tier.count)} · {Math.round((tier.count / total) * 100)}%
                    {tier.median_days != null ? ` · ${formatDays(tier.median_days)} median` : ""}
                  </span>
                </span>
                <span className="flex shrink-0 flex-col items-end gap-0.5 text-right">
                  <span className="text-foreground tabular-nums">{formatCurrency(tier.revenue)}</span>
                  <span className="text-xs text-muted-foreground">{tier.profit == null ? "Profit unavailable" : `${formatCurrency(tier.profit)} profit`}</span>
                </span>
              </div>
              <div aria-hidden="true" className="h-1 overflow-hidden rounded-full bg-muted-foreground/12">
                <div className="h-full rounded-full bg-primary/70" style={{ width: `${(tier.count / total) * 100}%` }} />
              </div>
            </li>
          ))}
        </RowList>
      )}
    </PageSection>
  );
}

function saleCount(count: number): string {
  return `${count} sold`;
}

function formatSold(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function addDays(date: Date, days: number): Date {
  const next = new Date(date);
  next.setDate(next.getDate() + days);
  return next;
}

function isoDay(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

function customHeading(start: string, end: string): string {
  const format = (value: string) =>
    new Date(`${value}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  return start === end ? format(start) : `${format(start)} – ${format(end)}`;
}
