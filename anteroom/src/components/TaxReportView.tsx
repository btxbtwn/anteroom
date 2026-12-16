import { useState } from "react";
import { usePageActive } from "../app/pageActive";
import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "../api/client";
import type { TaxCurrencyReport, TaxReport } from "../api/taxReport";
import { pollMs } from "../api/polling";
import { formatCurrency } from "./analyticsFormat";
import { AccountingChoice, expenseMoney } from "./BusinessExpenses";
import { downloadFile } from "./downloadFile";
import { marketplaceName } from "./marketplaceNames";
import { Stat, StatGrid } from "./AnalyticsStat";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import {
  EmptyRow,
  FormError,
  FormField,
  PageError,
  PageHeader,
  PageNote,
  PageSection,
  PageSkeleton,
  Panel,
} from "./WorkspacePage";

const PATH = "/api/business-expenses";
const MARKETPLACES = ["ebay", "etsy", "poshmark", "mercari", "depop"] as const;
const QUARTERS = [
  { value: "full", label: "Full year" },
  { value: "1", label: "Q1 (Jan-Mar)" },
  { value: "2", label: "Q2 (Apr-Jun)" },
  { value: "3", label: "Q3 (Jul-Sep)" },
  { value: "4", label: "Q4 (Oct-Dec)" },
] as const;
const NOT_ADVICE = "This summary is for planning only and is not tax advice. Confirm figures and line mappings with a tax professional.";

function pad(value: number) {
  return String(value).padStart(2, "0");
}

function periodDates(year: number, quarter: string, today: string) {
  const startMonth = quarter === "full" ? 1 : (Number(quarter) - 1) * 3 + 1;
  const endMonth = quarter === "full" ? 12 : startMonth + 2;
  const start = `${year}-${pad(startMonth)}-01`;
  const lastDay = new Date(Date.UTC(year, endMonth, 0)).getUTCDate();
  const rawEnd = `${year}-${pad(endMonth)}-${pad(lastDay)}`;
  return { start, end: rawEnd > today ? today : rawEnd };
}

function marketplaceComparison(currency: TaxCurrencyReport, market: TaxCurrencyReport["marketplaces"][number]) {
  if (market.reported_1099k_cents == null) return "No 1099-K entered";
  if (market.difference_cents === 0) return "Matches recorded gross sales";
  const direction = market.difference_cents != null && market.difference_cents > 0 ? "higher" : "lower";
  return `1099-K is ${direction} by ${expenseMoney(Math.abs(market.difference_cents ?? 0), currency.currency)}`;
}

export function TaxReportView() {
  const pageActive = usePageActive();
  const [today] = useState(() => new Date().toISOString().slice(0, 10));
  const currentYear = Number(today.slice(0, 4));
  const years = Array.from({ length: 6 }, (_, index) => currentYear - index);
  const [year, setYear] = useState(currentYear);
  const [quarter, setQuarter] = useState("full");
  const [mode, setMode] = useState<"accrual" | "cash">("accrual");
  const [reported, setReported] = useState<Record<string, string>>({});
  const [downloadError, setDownloadError] = useState("");

  const { start, end } = periodDates(year, quarter, today);
  const valid = Boolean(start && end && start <= end);
  const params = new URLSearchParams({ start, end, mode });
  const entered = Object.fromEntries(
    MARKETPLACES.map((market) => [market, reported[market]?.trim() ?? ""])
      .filter(([, amount]) => amount !== ""),
  );
  if (Object.keys(entered).length) params.set("k1099", JSON.stringify(entered));
  const queryString = params.toString();
  const report = useQuery({
    queryKey: ["tax-report", queryString],
    queryFn: ({ signal }) => api.businessExpenses.taxReport(queryString, signal),
    enabled: pageActive && valid,
    placeholderData: keepPreviousData,
    refetchInterval: pageActive ? () => pollMs(60_000) : false,
    refetchOnWindowFocus: pageActive,
  });
  const data: TaxReport | undefined = report.data;

  const download = () => {
    setDownloadError("");
    void downloadFile(`${PATH}/tax-report.csv?${queryString}`, "tax-report.csv")
      .catch((error: unknown) => setDownloadError(String(error)));
  };

  return (
    <>
      <PageHeader>
        <h2 className="text-xl font-semibold">Tax summary</h2>
        <div className="flex flex-wrap items-end gap-2">
          <FormField label="Tax year">
            <Select value={String(year)} onValueChange={(value) => { if (value) setYear(Number(value)); }}>
              <SelectTrigger aria-label="Tax year" className="w-28">
                <SelectValue>{year}</SelectValue>
              </SelectTrigger>
              <SelectPopup>
                {years.map((option) => <SelectItem key={option} value={String(option)}>{option}</SelectItem>)}
              </SelectPopup>
            </Select>
          </FormField>
          <FormField label="Quarter">
            <Select value={quarter} onValueChange={(value) => { if (value) setQuarter(value); }}>
              <SelectTrigger aria-label="Tax quarter" className="w-40">
                <SelectValue>{QUARTERS.find((option) => option.value === quarter)?.label}</SelectValue>
              </SelectTrigger>
              <SelectPopup>
                {QUARTERS.map((option) => <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>)}
              </SelectPopup>
            </Select>
          </FormField>
          <AccountingChoice mode={mode} setMode={setMode} />
          <Button variant="outline" disabled={!valid || report.isFetching} onClick={download}>Export CSV</Button>
        </div>
      </PageHeader>
      <PageNote>{data?.disclaimer ?? NOT_ADVICE}</PageNote>
      {downloadError ? <FormError>{downloadError}</FormError> : null}
      {!valid ? <FormError>Choose a valid tax period.</FormError> : null}

      <PageSection
        title="1099-K reconciliation"
        description="Enter the gross amount from each marketplace's 1099-K in USD to compare with recorded gross sales. Amounts are not saved; they recalculate this view."
      >
        <Panel divided={false}>
          <div className="grid gap-3 p-3 sm:grid-cols-2 sm:p-4 lg:grid-cols-5">
            {MARKETPLACES.map((market) => (
              <label key={market} className="flex min-w-0 flex-col gap-1">
                <span className="text-xs text-muted-foreground">{marketplaceName(market)}</span>
                <Input
                  type="number"
                  inputMode="decimal"
                  min="0"
                  step="0.01"
                  placeholder="0.00"
                  aria-label={`1099-K gross amount for ${marketplaceName(market)}`}
                  value={reported[market] ?? ""}
                  onChange={(event) => setReported((current) => ({ ...current, [market]: event.target.value }))}
                />
              </label>
            ))}
          </div>
        </Panel>
      </PageSection>

      {valid && report.isPending && <PageSkeleton cards={3} />}
      {valid && report.error && <PageError message={report.error.message} />}

      {data ? (
        <>
          {data.warnings.length ? (
            <PageSection title="Data warnings">
              <Panel divided>
                <ul className="flex flex-col gap-1 p-3 text-xs text-muted-foreground sm:p-4">
                  {data.warnings.map((warning) => <li key={warning}>{warning}</li>)}
                </ul>
              </Panel>
            </PageSection>
          ) : null}

          {data.currencies.length === 0 ? (
            <EmptyRow>No sales or expenses in this period.</EmptyRow>
          ) : data.currencies.map((currency) => (
            <div key={currency.currency} className="flex flex-col gap-8">
              <PageSection title={`Tax summary - ${currency.currency}`}>
                <StatGrid>
                  <Stat label="Gross sales" value={expenseMoney(currency.gross_sales_cents, currency.currency)} />
                  <Stat label="Refunds" value={expenseMoney(currency.refunds_cents, currency.currency)} />
                  <Stat label="Net revenue" value={expenseMoney(currency.net_revenue_cents, currency.currency)} hint="Gross sales plus collected shipping, less refunds" />
                  <Stat label="Marketplace fees" value={expenseMoney(currency.fees_cents, currency.currency)} />
                  <Stat label="Shipping collected" value={expenseMoney(currency.shipping_credit_cents, currency.currency)} />
                  <Stat label="Shipping costs" value={expenseMoney(currency.shipping_cost_cents, currency.currency)} />
                  <Stat
                    label={data.mode === "accrual" ? "Cost of goods sold" : "Inventory purchases"}
                    value={expenseMoney(currency.cogs_cents, currency.currency)}
                    hint={`${currency.cogs_line_us} · ${currency.cogs_line_ca}`}
                  />
                  <Stat label="Operating expenses" value={expenseMoney(currency.operating_expenses_cents, currency.currency)} />
                  <Stat
                    label="Net profit"
                    value={expenseMoney(currency.net_profit_cents, currency.currency)}
                    negative={currency.net_profit_cents < 0}
                  />
                </StatGrid>
              </PageSection>

              <PageSection
                title="Marketplace reconciliation"
                description="Recorded gross sales compared with any 1099-K amount you entered for this currency."
              >
                {currency.marketplaces.length === 0 ? (
                  <EmptyRow>No marketplace sales recorded in this period.</EmptyRow>
                ) : (
                  <Panel divided>
                    {currency.marketplaces.map((market) => (
                      <div key={market.marketplace} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-3 py-2.5 text-sm sm:px-4">
                        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                          <span className="text-foreground">{marketplaceName(market.marketplace)}</span>
                          <span className="text-xs text-muted-foreground">
                            {market.lines} {market.lines === 1 ? "sale line" : "sale lines"} · recorded gross sales {expenseMoney(market.gross_sales_cents, currency.currency)}
                            {market.incomplete_sales ? ` · ${market.incomplete_sales} incomplete` : ""}
                          </span>
                        </span>
                        <span className="text-right text-xs text-muted-foreground">
                          {market.reported_1099k_cents != null ? `1099-K ${expenseMoney(market.reported_1099k_cents, currency.currency)} · ` : ""}
                          {marketplaceComparison(currency, market)}
                        </span>
                      </div>
                    ))}
                  </Panel>
                )}
              </PageSection>

              <PageSection
                title="Expense categories and tax lines"
                description="Operating expenses grouped by category and mapped to common US and Canadian lines. Inventory purchases and cost of goods sold are in the summary above."
              >
                {currency.expenses.length === 0 ? (
                  <EmptyRow>No operating expenses in this period.</EmptyRow>
                ) : (
                  <Panel divided>
                    {currency.expenses.map((expense) => (
                      <div key={expense.category} className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1 px-3 py-2.5 text-sm sm:px-4">
                        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                          <span className="text-foreground">{expense.label}</span>
                          <span className="break-words text-xs text-muted-foreground">{expense.schedule_c_us}</span>
                          <span className="break-words text-xs text-muted-foreground">{expense.schedule_c_ca}</span>
                        </span>
                        <span className="shrink-0 tabular-nums text-foreground">{expenseMoney(expense.amount_cents, currency.currency)}</span>
                      </div>
                    ))}
                  </Panel>
                )}
              </PageSection>
            </div>
          ))}

          <PageSection
            title="Unsold inventory"
            description="Active listings and their recorded cost. Inventory cost has no currency; it is shown as recorded."
          >
            <StatGrid>
              <Stat label="Active listings" value={String(data.inventory.active_listings)} />
              <Stat label="With recorded cost" value={String(data.inventory.cost_known)} />
              <Stat
                label="Recorded unsold cost"
                value={data.inventory.unsold_cost_cents == null ? null : formatCurrency(data.inventory.unsold_cost_cents / 100)}
              />
            </StatGrid>
          </PageSection>
        </>
      ) : null}
    </>
  );
}
