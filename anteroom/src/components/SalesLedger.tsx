import { cn } from "../lib/utils";
import { usePageActive } from "../app/pageActive";
import { useMemo, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DownloadIcon, ListFilterIcon, RefreshCwIcon } from "lucide-react";
import { api } from "../api/client";
import { browserTimeZone } from "../api/home";
import { localDay, localLastThirtyDays, salesLedgerQuery, salesOverviewQuery, shiftIsoDay } from "../api/pageQueries";
import { downloadFile } from "./downloadFile";
import { dayRange, formatCurrency } from "./analyticsFormat";
import { MissingAmountsNotice } from "./MissingAmounts";
import { SALE_FORM_FIELDS, showSaleChange, type ReturnReason, type SaleFormField, type SalesLedgerPage, type SalesLedgerRow } from "../api/salesLedger";
import { pollMs } from "../api/polling";
import { marketplaceName } from "./marketplaceNames";
import { SalesOverview } from "./SalesOverview";
import { STOCK_LOCATIONS_QUERY_KEY } from "./settings/StockLocationsRow";
import { EmptyRow, PageError, PageHeader, PageNote, PageSection, PageSkeleton, Panel } from "./WorkspacePage";
import { Button } from "./ui/button";
import { Dialog, DialogDescription, DialogFooter, DialogHeader, DialogPanel, DialogPopup, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { Menu, MenuItem, MenuPopup, MenuTrigger } from "./ui/menu";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { Switch } from "./ui/switch";
import { Textarea } from "./ui/textarea";
import { confirmDialog } from "../ui/confirmDialog";
import { useDebouncedValue } from "../lib/useDebouncedValue";

const MARKETS = ["ebay", "etsy", "poshmark", "mercari", "depop", "other"];

export function ledgerMoney(value: string | null | undefined, currency: string | undefined): string {
  return value == null || !currency ? "Not recorded" : formatCurrency(value, currency);
}

function formatSaleDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const parsed = new Date(iso);
  return Number.isNaN(parsed.getTime()) ? iso.slice(0, 10) : localDay(parsed);
}

const PERIOD_LABELS: Record<string, string> = { "1": "Today", "30": "Last 30 days", "90": "Last 90 days", "365": "Last year", all: "All time", custom: "Custom dates" };

export function SalesLedgerSummary({ summary }: { summary: SalesLedgerPage["summary"] }) {
  // Dollar totals are in the figures above; other currencies keep their own.
  const other = summary.currencies.filter((group) => group.currency !== "USD");
  const returns = summary.returns;
  const returnReasons = (returns?.reasons ?? []).map((entry) => `${entry.label} ${entry.count}`).join(", ");
  return <>
    <PageNote>{[
      summary.lines === 1 ? "1 sale record" : `${summary.lines} sale records`,
      summary.needs_review ? `${summary.needs_review} need review` : "",
      summary.unmatched ? `${summary.unmatched} need an inventory link` : "",
      returns?.count ? `${returns.count} ${returns.count === 1 ? "return" : "returns"} recorded${returnReasons ? ` (${returnReasons})` : ""}` : "",
    ].filter(Boolean).join(" · ")}</PageNote>
    {other.length ? <div className="grid gap-3">
      {other.map((group) => <Panel key={group.currency} className="space-y-2 p-3" divided={false}>
        <p className="text-sm font-medium">Sales in {group.currency}</p>
        <dl className="grid grid-cols-2 gap-4 tabular-nums">
          <div><dt className="text-xs text-muted-foreground">Net revenue</dt><dd className={cn("mt-1", group.net_revenue == null ? "text-sm text-muted-foreground" : "text-xl font-semibold")}>{ledgerMoney(group.net_revenue, group.currency)}</dd><dd className="mt-1 text-xs text-muted-foreground">known on {group.net_known} of {group.lines} lines</dd></div>
          <div><dt className="text-xs text-muted-foreground">Recorded profit</dt><dd className={cn("mt-1", group.profit == null ? "text-sm text-muted-foreground" : "text-xl font-semibold")}>{ledgerMoney(group.profit, group.currency)}</dd><dd className="mt-1 text-xs text-muted-foreground">known on {group.profit_known} of {group.lines} lines</dd></div>
        </dl>
      </Panel>)}
    </div> : null}
  </>;
}

export function SalesLedger({ onOpenListing }: { onOpenListing: (id: string) => void }) {

  const queryClient = useQueryClient();
  const pageActive = usePageActive();
  const timezone = useMemo(() => browserTimeZone(), []);
  const [initial] = useState(() => localLastThirtyDays());
  const today = initial.end;
  const [start, setStart] = useState(initial.start);
  const [end, setEnd] = useState(today);
  const [marketplace, setMarketplace] = useState("all");
  const [search, setSearch] = useState("");
  const q = useDebouncedValue(search.trim(), 300);
  const [attention, setAttention] = useState("all");
  const [sort, setSort] = useState("newest");
  const [period, setPeriod] = useState("30");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<SalesLedgerRow | null>(null);
  const [returning, setReturning] = useState<SalesLedgerRow | null>(null);
  const [editor, setEditor] = useState(0);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [exportError, setExportError] = useState("");
  const filters = { start, end, q, attention, sort, timezone, ...(marketplace !== "all" ? { marketplace } : {}) };
  const valid = Boolean(start && end && start >= "1970-01-01" && start <= end && end <= today);
  const query = useQuery({ ...salesLedgerQuery(filters, page),
    placeholderData: keepPreviousData,
    enabled: pageActive && valid,
    refetchInterval: pageActive ? (ledger) => pollMs(15000, ledger) : false,
    refetchOnWindowFocus: pageActive });
  const data = valid ? query.data : undefined;
  const allTime = period === "all";
  const overview = useQuery({
    ...salesOverviewQuery(allTime ? null : start, end, marketplace, timezone),
    enabled: pageActive && valid, placeholderData: keepPreviousData,
    refetchInterval: pageActive ? (figures) => pollMs(15000, figures) : false,
    refetchOnWindowFocus: pageActive,
  });
  const filtered = search || attention !== "all" || marketplace !== "all" || sort !== "newest" || period !== "30";
  const clearFilters = () => { setSearch(""); setAttention("all"); setMarketplace("all"); setSort("newest"); setPeriod("30"); setEnd(today); setStart(shiftIsoDay(today, -29)); setPage(1); };
  const refreshing = query.isFetching || overview.isFetching;
  const filterCount = [search, attention !== "all", marketplace !== "all", sort !== "newest"].filter(Boolean).length;
  const periodLabel = `${period === "custom" && valid ? dayRange(start, end) : PERIOD_LABELS[period]} · ${marketplace === "all" ? "All marketplaces" : marketplaceName(marketplace)}`;
  const exportCsv = (href: string, filename: string) => {
    setExportError("");
    downloadFile(href, filename).catch((cause: unknown) => setExportError(cause instanceof Error ? cause.message : "Could not download this export."));
  };
  const showMissing = (on: boolean) => { setAttention(on ? "missing" : "all"); setPage(1); };
  const refreshSales = (conversationId: string | null) => {
    void queryClient.invalidateQueries({ queryKey: ["sales-ledger"] });
    void queryClient.invalidateQueries({ queryKey: ["marketplace-sales"] });
    void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    void queryClient.invalidateQueries({ queryKey: ["conversation", conversationId] });
    void queryClient.invalidateQueries({ queryKey: ["analytics"] });
    void queryClient.invalidateQueries({ queryKey: ["home"] });
  };
  // Only a sale the seller recorded can go: a marketplace's own sale would come back on its next check.
  const remove = useMutation({ mutationFn: (row: SalesLedgerRow) => api.salesLedger.remove(row.id, row.financial_revision),
    retry: false, onSuccess: (_result, row) => { showSaleChange(queryClient, { removed: row.id }); refreshSales(row.conversation_id); } });
  const askRemove = async (row: SalesLedgerRow) => {
    const what = `${row.title || "this item"} on ${marketplaceName(row.marketplace)}, ${row.sold_at ? row.sold_at.slice(0, 10) : "no date"}`;
    if (await confirmDialog(`Delete this sale record?\nThe sale you recorded for ${what} is removed from Sales records and Analytics. Nothing changes on any marketplace.`,
      { variant: "destructive", confirmLabel: "Delete sale" })) remove.mutate(row);
  };
  return <>
    <PageHeader>
      {/* Phones: period, Filters and Export on one row so the figures come first. */}
      <div className="flex flex-wrap items-center gap-2">
        <Select value={period} onValueChange={value => {
          if (!value) return;
          setPeriod(value); setPage(1);
          if (value !== "custom") { setEnd(today); setStart(value === "all" ? "1970-01-01" : shiftIsoDay(today, -(Number(value) - 1))); }
        }}><SelectTrigger aria-label="Sales period" className="w-36 shrink-0 sm:w-auto sm:min-w-0"><SelectValue>{PERIOD_LABELS[period]}</SelectValue></SelectTrigger><SelectPopup>
          {Object.entries(PERIOD_LABELS).map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}
        </SelectPopup></Select>
        <Button size="sm" variant="outline" className="sm:hidden" aria-expanded={filtersOpen} aria-controls="sales-filters" onClick={() => setFiltersOpen(!filtersOpen)}>
          <ListFilterIcon aria-hidden />Filters{filterCount ? ` (${filterCount})` : ""}
        </Button>
        <div id="sales-filters" className={cn(filtersOpen ? "grid" : "hidden", "order-last w-full grid-cols-2 gap-2 sm:order-none sm:flex sm:min-w-0 sm:flex-1 sm:flex-wrap sm:items-center")}>
          <Input type="search" aria-label="Search sales" placeholder="Search item title or order number" className="col-span-2 min-w-0 sm:w-auto sm:min-w-36 sm:flex-1" value={search} onChange={event => { setSearch(event.target.value); setPage(1); }} />
          <Select value={marketplace} onValueChange={(value) => { if (value) setMarketplace(value); setPage(1); }}>
            <SelectTrigger aria-label="Sales marketplace" className="w-full sm:w-auto sm:min-w-0 sm:shrink-0"><SelectValue>{marketplace === "all" ? "All marketplaces" : marketplaceName(marketplace)}</SelectValue></SelectTrigger>
            <SelectPopup><SelectItem value="all">All marketplaces</SelectItem>{MARKETS.map((market) => <SelectItem key={market} value={market}>{marketplaceName(market)}</SelectItem>)}</SelectPopup>
          </Select>
          <Select value={attention} onValueChange={value => { if (value) setAttention(value); setPage(1); }}>
            <SelectTrigger aria-label="Sales completeness" className="w-full sm:w-auto sm:min-w-0 sm:shrink-0"><SelectValue>{({ all: "All records", missing: "Missing sale data", review: "Needs review", loss: "Losses" } as Record<string, string>)[attention]}</SelectValue></SelectTrigger><SelectPopup>
              <SelectItem value="all">All records</SelectItem><SelectItem value="missing">Missing sale data</SelectItem><SelectItem value="review">Needs review</SelectItem><SelectItem value="loss">Losses</SelectItem>
            </SelectPopup></Select>
          <Select value={sort} onValueChange={value => { if (value) setSort(value); setPage(1); }}>
            <SelectTrigger aria-label="Sort sales" className="w-full sm:w-auto sm:min-w-0 sm:shrink-0"><SelectValue>{({ newest: "Newest first", oldest: "Oldest first", title: "Item title" } as Record<string, string>)[sort]}</SelectValue></SelectTrigger><SelectPopup><SelectItem value="newest">Newest first</SelectItem><SelectItem value="oldest">Oldest first</SelectItem><SelectItem value="title">Item title</SelectItem></SelectPopup>
          </Select>
          {filtered ? <Button size="sm" variant="ghost" className="col-span-2 justify-self-end sm:shrink-0" onClick={clearFilters}>Clear filters</Button> : null}
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          <Button size="icon-sm" variant="ghost" aria-label="Refresh sales" title="Refresh sales" disabled={!valid || refreshing}
            onClick={() => { void query.refetch(); void overview.refetch(); }}>
            <RefreshCwIcon aria-hidden className={cn(refreshing && "animate-spin")} />
          </Button>
          <Menu>
            <MenuTrigger render={<Button size="sm" variant="outline" aria-label="Export CSV" />}>
              <DownloadIcon aria-hidden /><span className="hidden sm:inline">Export</span>
            </MenuTrigger>
            <MenuPopup align="end" width="content">
              <MenuItem disabled={!valid} onClick={() => exportCsv(api.salesLedger.salesCsv(filters), "anteroom-sales.csv")}>Export sales CSV</MenuItem>
              <MenuItem onClick={() => exportCsv(api.salesLedger.inventoryCsv(), "anteroom-inventory.csv")}>Export inventory CSV</MenuItem>
            </MenuPopup>
          </Menu>
        </div>
      </div>
      {exportError ? <PageError message={exportError} /> : null}
      {period === "custom" ? <div className="flex flex-wrap items-end gap-3 text-xs">
        <label className="block space-y-1">Sales from<Input type="date" min="1970-01-01" max={end || today} value={start} onChange={(event) => { setStart(event.target.value); setPage(1); }} /></label>
        <label className="block space-y-1">Through<Input type="date" min={start || "1970-01-01"} max={today} value={end} onChange={(event) => { setEnd(event.target.value); setPage(1); }} /></label>
      </div> : null}
    </PageHeader>
    {valid && overview.data ? <SalesOverview data={overview.data} period={periodLabel} marketplaceChosen={marketplace !== "all"} /> : null}
    {valid && overview.error ? <PageError message={overview.error.message} /> : null}
    {!valid ? <PageNote>Choose a valid date range through today.</PageNote> : query.isPending ? <PageSkeleton label="Loading sales records…" /> : null}
    {query.error ? <PageError message={query.error.message} /> : null}
    {data ? <>
      <MissingAmountsNotice records={data.summary.missing_records} counts={data.summary.missing_counts}
        action={<Button size="sm" variant="outline" onClick={() => showMissing(attention !== "missing")}>
          {attention === "missing" ? "Show all sales" : "Show these sales"}</Button>} />
      <SalesLedgerSummary summary={data.summary} />
      {remove.error ? <PageError message={remove.error.message} /> : null}
      <PageSection title="Sales records" description="Record totals after discounts; leave an amount blank if unknown.">
        {data.rows.length ? <ul className="divide-y divide-border/50 overflow-hidden rounded-xl border border-border/60 bg-card/40">{data.rows.map((row) => <li key={row.id} className="flex min-w-0 flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3 text-sm">
          <div className="flex min-w-0 flex-1 basis-48 flex-col gap-0.5 break-words"><p className="font-medium">{row.title || `${marketplaceName(row.marketplace)} order ${row.order_id}`}</p>
            <p className="text-xs text-muted-foreground">{formatSaleDay(row.sold_at) || "Sale date missing"} · {marketplaceName(row.marketplace)} · {row.order_status.replace(/_/g, " ")} · quantity {row.quantity ?? "unknown"}</p>
            {row.return ? <p className="text-xs text-muted-foreground">Return recorded: {row.return.label} · {row.return.restocked_at ? "restocked" : "not restocked"}</p> : null}
            {row.missing_sale_data?.length ? <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warning" />
              Missing {row.missing_sale_data.join(", ")}</p> : null}
            <details className="text-2xs text-muted-foreground"><summary className="cursor-pointer">Order details</summary><p className="font-mono">Order {row.order_id} · line {row.line_id}</p></details>
            {row.financials_stale ? <p className="text-xs text-warning-foreground">Order changed or recorded amounts need review.</p> : null}
          </div>
          <dl className="grid w-full grid-cols-3 gap-4 text-right text-xs tabular-nums sm:w-72">
            <div><dt className="text-muted-foreground">Sale price</dt><dd className="mt-1">{ledgerMoney(row.financials?.item_revenue, row.financials?.currency)}</dd></div>
            <div><dt className="text-muted-foreground">Fees</dt><dd className="mt-1">{ledgerMoney(row.financials?.fees, row.financials?.currency)}</dd></div>
            <div><dt className="text-muted-foreground">Profit</dt><dd className={cn("mt-1 font-medium", row.profit == null ? "text-muted-foreground" : Number(row.profit) < 0 && "text-destructive-foreground")}><span className="sr-only">Profit: </span>{ledgerMoney(row.profit, row.financials?.currency)}</dd></div>
          </dl>
          <div className="flex flex-wrap gap-2">{row.conversation_id ? <Button size="xs" variant="ghost" onClick={() => onOpenListing(row.conversation_id!)}>Open item</Button> : null}
            <Button size="xs" variant="outline" onClick={() => { setSelected(row); setEditor((value) => value + 1); }}>Record amounts</Button>
            <Button size="xs" variant="outline" onClick={() => setReturning(row)}>{row.return ? "Edit return" : "Record return"}</Button>
            {row.source === "seller" ? <Button size="xs" variant="ghost-destructive" disabled={remove.isPending && remove.variables?.id === row.id}
              onClick={() => void askRemove(row)}>{remove.isPending && remove.variables?.id === row.id ? "Deleting…" : "Delete"}</Button> : null}</div>
        </li>)}</ul> : <EmptyRow>No sales match these filters. Widen the date range or clear filters.</EmptyRow>}
        <div className="flex flex-wrap items-center gap-2 text-xs"><span role="status">{data.summary.lines ? `${(page - 1) * 50 + 1}–${Math.min(page * 50, data.summary.lines)} of ${data.summary.lines} records` : "0 records"} · Page {page}</span><Button size="xs" variant="outline" disabled={page === 1 || query.isFetching} onClick={() => setPage(page - 1)}>Previous</Button><Button size="xs" variant="outline" disabled={!data.has_more || query.isFetching} onClick={() => setPage(page + 1)}>Next</Button></div>
      </PageSection>
    </> : null}
    {selected ? <FinancialEditor key={`${selected.id}:${editor}`} row={selected} onClose={() => setSelected(null)}
      onReload={(row) => { setSelected(row); setEditor((value) => value + 1); }} onSaved={(saved) => {
        showSaleChange(queryClient, { saved });
        refreshSales(selected.conversation_id);
        setSelected(null);
      }} /> : null}
    {returning ? <ReturnDialog key={returning.id} row={returning} onClose={() => setReturning(null)} onSaved={(saved) => {
      showSaleChange(queryClient, { saved });
      refreshSales(returning.conversation_id);
      setReturning(null);
    }} /> : null}
  </>;
}

function FinancialEditor({ row, onClose, onSaved, onReload }: { row: SalesLedgerRow; onClose: () => void; onSaved: (row: SalesLedgerRow) => void; onReload: (row: SalesLedgerRow) => void }) {
  const [today] = useState(() => localDay());
  const initialSoldOn = formatSaleDay(row.sold_at);
  const [soldOn, setSoldOn] = useState(initialSoldOn);
  const currency = row.financials?.currency || "USD";
  const [values, setValues] = useState<Record<SaleFormField, string>>(() => Object.fromEntries(SALE_FORM_FIELDS.map(([field]) => [field, row.financials?.[field] || ""])) as Record<SaleFormField, string>);
  // Refunds stay as recorded by the marketplace; sold_on is sent only when edited so marketplace timestamps stay intact.
  const save = useMutation({ mutationFn: () => api.salesLedger.save(row.id, {
    ...(soldOn !== initialSoldOn ? { sold_on: soldOn || null } : {}), currency,
    ...Object.fromEntries(SALE_FORM_FIELDS.map(([field]) => [field, values[field].trim().replace(/^\$/, "") || null])),
    expected_revision: row.financial_revision, expected_order_basis: row.order_basis,
  }), retry: false, onSuccess: onSaved });
  const reload = useMutation({ mutationFn: () => api.salesLedger.get(row.id), retry: false, onSuccess: onReload });
  const busy = save.isPending || reload.isPending;
  const refunds = row.financials?.refunds;
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <DialogPopup className="sm:max-w-xl"><DialogHeader className="shrink-0"><DialogTitle>Record sale amounts</DialogTitle><DialogDescription>Sold on {marketplaceName(row.marketplace)} · quantity {row.quantity ?? "unknown"} · {row.order_status.replace(/_/g, " ")}</DialogDescription></DialogHeader>
      <form className="flex min-h-0 flex-col" onSubmit={(event) => { event.preventDefault(); if (!busy) save.mutate(); }}><DialogPanel className="space-y-4">
        {row.financials_stale ? <PageNote>This order changed. Review every amount before saving again.</PageNote> : null}
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1 text-xs">Date<Input nativeInput type="date" min="1970-01-01" max={today} value={soldOn} disabled={busy} onChange={event => setSoldOn(event.target.value)} /></label>
          {SALE_FORM_FIELDS.map(([field, label]) => <label key={field} className="space-y-1 text-xs">{label}<Input inputMode="decimal" value={values[field]} placeholder="0.00" disabled={busy} onChange={(event) => setValues((previous) => ({ ...previous, [field]: event.target.value }))} /></label>)}
        </div>
        <PageNote>Cost of goods applies to this sale.{refunds != null && Number(refunds) !== 0 ? ` Refunded: ${ledgerMoney(refunds, currency)}.` : ""} Leave an amount blank if you don't know it. Nothing changes on any marketplace.</PageNote>
        {save.error ? <PageError message={save.error.message} /> : null}{reload.error ? <PageError message={reload.error.message} /> : null}
      </DialogPanel><DialogFooter className="shrink-0"><Button type="button" variant="ghost" disabled={busy} onClick={() => reload.mutate()}>Reload record</Button><Button type="button" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button><Button type="submit" disabled={busy}>{save.isPending ? "Saving…" : "Save amounts"}</Button></DialogFooter></form>
    </DialogPopup>
  </Dialog>;
}

const RETURN_REASONS: { value: ReturnReason; label: string }[] = [
  { value: "size", label: "Size" },
  { value: "fit", label: "Fit" },
  { value: "damaged", label: "Damaged" },
  { value: "not_as_described", label: "Not as described" },
  { value: "changed_mind", label: "Changed mind" },
  { value: "other", label: "Other" },
];

function returnCents(raw: string): number | null {
  const value = raw.trim().replace(/^\$/, "").replace(/,/g, "");
  if (!value) return null;
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) throw new Error("Enter a valid positive amount.");
  return Math.round(parsed * 100);
}

function ReturnDialog({ row, onClose, onSaved }: { row: SalesLedgerRow; onClose: () => void; onSaved: (sale: SalesLedgerRow) => void }) {
  const recorded = row.return ?? null;
  const pageActive = usePageActive();
  const locations = useQuery({
    queryKey: STOCK_LOCATIONS_QUERY_KEY,
    queryFn: api.stockLocations.list,
    enabled: pageActive,
    refetchOnWindowFocus: pageActive,
  });
  const [reason, setReason] = useState<ReturnReason>(recorded?.reason ?? "size");
  const existingRefund = row.financials?.refunds;
  const [refund, setRefund] = useState(
    recorded
      ? (recorded.refund_cents / 100).toFixed(2)
      : existingRefund && Number(existingRefund) !== 0 ? existingRefund : "",
  );
  const [shipping, setShipping] = useState(recorded?.return_shipping_cents ? (recorded.return_shipping_cents / 100).toFixed(2) : "");
  const [condition, setCondition] = useState(recorded?.returned_condition ?? "");
  const [note, setNote] = useState(recorded?.note ?? "");
  const [restock, setRestock] = useState(recorded ? Boolean(recorded.restocked_at) : Boolean(row.conversation_id));
  const [location, setLocation] = useState(recorded?.restock_location_id ?? "keep");
  const save = useMutation({
    mutationFn: () => api.salesLedger.returnSale(row.id, {
      reason,
      note: note.trim(),
      returned_condition: condition.trim() || null,
      restock: Boolean(row.conversation_id) && restock,
      restock_location_id: restock && location !== "keep" ? location : null,
      refund_cents: returnCents(refund),
      return_shipping_cents: returnCents(shipping) ?? 0,
      expected_revision: row.financial_revision,
    }),
    retry: false,
    onSuccess: (result) => onSaved(result.sale),
  });
  const busy = save.isPending;
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <DialogPopup className="sm:max-w-xl"><DialogHeader className="shrink-0">
      <DialogTitle>{recorded ? "Edit return" : "Record return"}</DialogTitle>
      <DialogDescription>{row.title || "Sale"} · {marketplaceName(row.marketplace)} · {row.order_status.replace(/_/g, " ")}</DialogDescription>
    </DialogHeader>
      <form className="flex min-h-0 flex-col" onSubmit={(event) => { event.preventDefault(); if (!busy) save.mutate(); }}>
        <DialogPanel className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs">Reason
              <Select value={reason} onValueChange={(value) => { if (value) setReason(value as ReturnReason); }} disabled={busy}>
                <SelectTrigger aria-label="Return reason"><SelectValue>{RETURN_REASONS.find((item) => item.value === reason)?.label}</SelectValue></SelectTrigger>
                <SelectPopup>{RETURN_REASONS.map((item) => <SelectItem key={item.value} value={item.value}>{item.label}</SelectItem>)}</SelectPopup>
              </Select>
            </label>
            <label className="space-y-1 text-xs">Refund total<Input inputMode="decimal" value={refund} placeholder="0.00" disabled={busy} onChange={(event) => setRefund(event.target.value)} /></label>
            <label className="space-y-1 text-xs">Return shipping cost<Input inputMode="decimal" value={shipping} placeholder="0.00" disabled={busy} onChange={(event) => setShipping(event.target.value)} /></label>
            <label className="space-y-1 text-xs">Returned condition<Input value={condition} placeholder="e.g. Like new, tags attached" maxLength={128} disabled={busy} onChange={(event) => setCondition(event.target.value)} /></label>
          </div>
          <div className="flex items-center justify-between gap-3 rounded-lg border border-border/60 p-3">
            <div><p className="text-sm font-medium">Restock this item</p><p className="text-xs text-muted-foreground">Off keeps it out of active inventory as unsellable.</p></div>
            <Switch aria-label="Restock this item" checked={restock && Boolean(row.conversation_id)} disabled={busy || !row.conversation_id} onCheckedChange={setRestock} />
          </div>
          {!row.conversation_id ? <PageNote>Link this sale to an inventory item before restocking it.</PageNote> : null}
          {restock && row.conversation_id ? <label className="block space-y-1 text-xs">Restock location
            <Select value={location} onValueChange={(value) => { if (value) setLocation(value); }} disabled={busy}>
              <SelectTrigger aria-label="Restock location"><SelectValue>{location === "keep" ? "Keep current location" : (locations.data?.locations.find((item) => item.id === location)?.name ?? "Selected location")}</SelectValue></SelectTrigger>
              <SelectPopup>
                <SelectItem value="keep">Keep current location</SelectItem>
                {(locations.data?.locations ?? []).map((item) => <SelectItem key={item.id} value={item.id}>{item.name} · {item.postal_code}</SelectItem>)}
              </SelectPopup>
            </Select>
          </label> : null}
          <label className="block space-y-1 text-xs">Return note
            <Textarea aria-label="Return note" value={note} rows={3} maxLength={2000} placeholder="What happened? No buyer details needed." disabled={busy} onChange={(event) => setNote(event.target.value)} />
          </label>
          <PageNote>Recording a return updates the refund and restock state, and records return shipping as a shipping-label expense. Nothing changes on any marketplace; relisting is a separate confirmed action.</PageNote>
          {save.error ? <PageError message={save.error.message} /> : null}
        </DialogPanel>
        <DialogFooter className="shrink-0"><Button type="button" variant="outline" disabled={busy} onClick={onClose}>Cancel</Button><Button type="submit" disabled={busy}>{busy ? "Saving…" : recorded ? "Save return" : "Record return"}</Button></DialogFooter>
      </form>
    </DialogPopup>
  </Dialog>;
}
