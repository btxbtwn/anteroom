# Tax summary report

**Analytics → Tax** is a local planning summary built from the seller's
recorded sales ledger, business expenses, and active inventory. It never calls
a marketplace and is **not tax advice**; confirm figures and line mappings
with a tax professional.

## What it shows

- Choose a tax year (`Full year` or `Q1`-`Q4`) and accounting mode (`Accrual`
  or `Cash`). The period end is capped at today for the current period.
- Per currency: gross sales, collected shipping, refunds, net revenue,
  marketplace fees, shipping costs, cost of goods sold (accrual) or inventory
  purchases (cash), operating expenses, and net profit. Totals come from the
  same sales/expense records as **Profit & loss**, so the two views reconcile.
- Marketplace rows show recorded gross sales compared with an optional
  1099-K gross amount entered in the view. Entered amounts are not saved; they
  recompute the comparison and CSV for the current view only. Reconciliation
  applies to USD reports.
- Operating expenses are grouped by category and mapped to common US
  Schedule C and Canadian T2125 lines. Inventory purchases and cost of goods
  sold are shown in the summary. Active listings with no recorded cost are
  excluded from unsold inventory value and called out in warnings.
- **Export CSV** downloads the same summary, marketplace comparison, expense
  mapping, inventory row, and warnings with a `start,end,mode,currency,section,...`
  header.

## Line mappings

| Category | US Schedule C (common line) | Canadian T2125 (common line) |
| --- | --- | --- |
| `inventory_purchases` | Schedule C, Part I, Line 4 - Cost of goods sold | T2125, Part 5, Line 8518 - Purchases |
| `sourcing_transportation` | Schedule C, Part II, Line 27a - Other expenses (sourcing transportation) | T2125, Part 4, Line 9200 - Travel |
| `shipping_supplies` | Schedule C, Part II, Line 22 - Supplies (shipping supplies) | T2125, Part 4, Line 8810 - Office expenses and supplies |
| `shipping_labels` | Schedule C, Part II, Line 27a - Other expenses (postage and shipping) | T2125, Part 4, Line 8780 - Postage and courier |
| `platform_fees` | Schedule C, Part II, Line 10 - Commissions and fees | T2125, Part 4, Line 9275 - Other expenses (platform fees) |
| `software_subscriptions` | Schedule C, Part II, Line 18 - Office expense (software) | T2125, Part 4, Line 8810 - Office expenses |
| `equipment` | Schedule C, Part II, Line 13 - Depreciation and section 179 (or Line 27a) | T2125, Part 4, Line 9936 - Capital cost allowance (or Line 8810) |
| `home_office` | Schedule C, Part II, Line 30 - Business use of home | T2125, Part 4, Line 9945 - Business-use-of-home expenses |
| `advertising` | Schedule C, Part II, Line 8 - Advertising | T2125, Part 4, Line 8521 - Advertising |
| `mileage` | Schedule C, Part II, Line 9 - Car and truck expenses | T2125, Part 4, Line 9281 - Motor vehicle expenses |
| `other` | Schedule C, Part II, Line 27a - Other expenses | T2125, Part 4, Line 9275 - Other expenses |

Mappings are common summaries, not jurisdiction-specific advice; line
numbers and eligibility vary by entity, year, and filing method.

## Source

Computation lives in `anteroom/server/anteroom/services/tax_report.py` and
shares `sales_ledger.sale_records` / `profit_and_loss.report` with the
existing P&L view. Routes are under `/api/business-expenses/tax-report` and
`/api/business-expenses/tax-report.csv`. Missing figures are disclosed as
warnings and are not silently read as zero; an amount with no recorded value
stays unknown.
