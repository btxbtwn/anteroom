import type { QueryClient } from "@tanstack/react-query";

const FINANCIAL_FIELDS = ["item_revenue", "shipping_credit", "refunds", "fees", "shipping_cost", "item_cost"] as const;
export type FinancialField = (typeof FINANCIAL_FIELDS)[number];
/** Editable amounts needed to complete a sale record. */
export const SALE_FORM_FIELDS = [
  ["item_revenue", "Sale price"], ["shipping_credit", "Shipping the buyer paid"], ["fees", "Fees"], ["shipping_cost", "Shipping you paid"],
  ["item_cost", "Cost of goods"],
] as const satisfies readonly (readonly [FinancialField, string])[];
export type SaleFormField = (typeof SALE_FORM_FIELDS)[number][0];
export type FinancialEntry = { currency: string } & Record<FinancialField, string | null>;
export type ReturnReason = "size" | "fit" | "damaged" | "not_as_described" | "changed_mind" | "other";
export interface SaleReturn {
  id: string;
  sale_id: string;
  conversation_id: string | null;
  reason: ReturnReason;
  label: string;
  note: string;
  returned_condition: string | null;
  refund_cents: number;
  return_shipping_cents: number;
  restock_location_id: string | null;
  return_expense_id: string | null;
  restocked_at: string | null;
  created_at: string;
  updated_at: string;
}
export interface ReturnInput {
  reason: ReturnReason;
  note?: string;
  returned_condition?: string | null;
  restock?: boolean;
  restock_location_id?: string | null;
  refund_cents?: number | null;
  return_shipping_cents?: number;
  expected_revision: number;
}
export interface ReturnsSummary {
  count: number;
  restocked: number;
  refund_cents: number;
  return_shipping_cents: number;
  reasons: { reason: ReturnReason; label: string; count: number }[];
}
export interface SalesLedgerRow {
  financials_source?: string;
  missing_sale_data?: string[];
  id: string;
  marketplace: string;
  order_id: string;
  line_id: string;
  listing_id: string | null;
  quantity: number | null;
  order_status: string;
  /** Who reported it: "seller" for Mark as sold, the only kind a seller can delete. */
  source: string;
  alert_state: string;
  conversation_id: string | null;
  title: string | null;
  sold_at: string | null;
  received_at: string;
  financials: FinancialEntry | null;
  financials_stale: boolean;
  financial_revision: number;
  financials_updated_at: string | null;
  order_basis: string;
  net_revenue: string | null;
  profit: string | null;
  return?: SaleReturn | null;
}
export interface SalesLedgerFilters { start: string; end: string; marketplace?: string; conversation_id?: string; q?: string; attention?: string; sort?: string; timezone?: string }
/** Amounts left out keep their saved value. */
export type FinancialSave = { currency: string } & Partial<Record<FinancialField, string | null>> & { expected_revision: number; expected_order_basis: string; sold_on?: string | null };
export interface SalesLedgerPage {
  rows: SalesLedgerRow[];
  page: number;
  has_more: boolean;
  summary: {
    lines: number;
    unmatched: number;
    needs_review: number;
    /** Sales missing any amount, and how many lack each one. */
    missing_records: number;
    missing_counts: { label: string; count: number }[];
    currencies: { currency: string; lines: number; net_known: number; profit_known: number; net_revenue: string | null; profit: string | null }[];
    returns?: ReturnsSummary;
  };
}
export function salesLedgerParams(filters: SalesLedgerFilters, page?: number): string {
  const params = new URLSearchParams({ start: filters.start, end: filters.end });
  if (filters.marketplace) params.set("marketplace", filters.marketplace);
  if (filters.conversation_id) params.set("conversation_id", filters.conversation_id);
  for (const key of ["q", "attention", "sort", "timezone"] as const) if (filters[key]) params.set(key, filters[key]);
  if (page != null) params.set("page", String(page));
  return params.toString();
}
export interface SalesOverviewFigures {
  count: number;
  revenue: number;
  revenue_known: number;
  profit: number | null;
  profit_known: number;
  fees_known: number;
  shipping_known?: number;
  median_days: number | null;
  days_known: number;
  sell_through: number | null;
}
/** Figures and charts for one period (whole UTC days; no start means all time) and marketplace. */
export interface SalesOverview {
  start: string | null;
  end: string;
  undated_sales: number;
  current: SalesOverviewFigures;
  previous: (SalesOverviewFigures & { start: string; end: string }) | null;
  weeks: { start: string; count: number; revenue: number; revenue_known: number }[];
  weeks_truncated: boolean;
  marketplaces: { id: string; count: number; revenue: number; revenue_known: number }[];
}
export function salesOverviewParams(filters: { start: string | null; end: string; marketplace?: string; timezone?: string }): string {
  const params = new URLSearchParams({ end: filters.end });
  if (filters.start) params.set("start", filters.start);
  if (filters.marketplace) params.set("marketplace", filters.marketplace);
  if (filters.timezone) params.set("timezone", filters.timezone);
  return params.toString();
}

/**
 * The seller's own save or removal shows in every cached ledger page at once.
 * The hosted ledger is rebuilt at most every few seconds while the shop keeps
 * changing; the re-read that follows brings the totals.
 */
export function showSaleChange(client: QueryClient, change: { saved: SalesLedgerRow } | { removed: string }): void {
  client.setQueriesData<SalesLedgerPage>({ queryKey: ["sales-ledger"] }, (page) => {
    if (!Array.isArray(page?.rows)) return page;
    const rows = "saved" in change
      ? page.rows.map((row) => (row.id === change.saved.id ? change.saved : row))
      : page.rows.filter((row) => row.id !== change.removed);
    return { ...page, rows };
  });
}
