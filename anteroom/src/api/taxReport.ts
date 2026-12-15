export interface TaxMarketplace {
  marketplace: string;
  lines: number;
  gross_sales_cents: number;
  refunds_cents: number;
  fees_cents: number;
  shipping_credit_cents: number;
  shipping_cost_cents: number;
  incomplete_sales: number;
  reported_1099k_cents: number | null;
  difference_cents: number | null;
}

export interface TaxExpenseLine {
  category: string;
  label: string;
  amount_cents: number;
  count: number;
  schedule_c_us: string;
  schedule_c_ca: string;
}

export interface TaxCurrencyReport {
  currency: string;
  gross_sales_cents: number;
  shipping_credit_cents: number;
  refunds_cents: number;
  net_revenue_cents: number;
  fees_cents: number;
  shipping_cost_cents: number;
  cogs_cents: number;
  cogs_line_us: string;
  cogs_line_ca: string;
  operating_expenses_cents: number;
  net_profit_cents: number;
  incomplete_sales: number;
  expenses: TaxExpenseLine[];
  marketplaces: TaxMarketplace[];
}

export interface TaxInventory {
  active_listings: number;
  cost_known: number;
  unsold_cost_cents: number | null;
}

export interface TaxReport {
  start: string;
  end: string;
  mode: "accrual" | "cash";
  currencies: TaxCurrencyReport[];
  inventory: TaxInventory;
  warnings: string[];
  disclaimer: string;
}
