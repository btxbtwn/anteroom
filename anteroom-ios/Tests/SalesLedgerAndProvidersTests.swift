import Foundation

private var failures = 0
private func check(_ condition: Bool, _ message: String) {
    if !condition {
        fputs("FAIL: \(message)\n", stderr)
        failures += 1
    }
}

@main
struct SalesLedgerAndProvidersTests {
    static func main() throws {
        check(SalesLedgerRow.fields == ["item_revenue", "shipping_credit", "fees", "shipping_cost", "item_cost"],
              "sale record form asks for cost of goods last")
        check(SalesLedgerRow.labels["item_cost"] == "Cost of goods", "cost of goods has a label")

        let row = try JSONDecoder().decode(SalesLedgerRow.self, from: Data(#"""
        {"id":"sale-1","marketplace":"ebay","order_id":"1","line_id":"1","order_status":"paid",
         "financials":{"currency":"USD","item_revenue":"20.00","item_cost":"12.50"},
         "financials_stale":false,"financial_revision":2,"order_basis":"abc","missing_sale_data":[]}
        """#.utf8))
        check(row.financials?["item_cost"] == "12.50", "item cost decodes from the sale record")

        check(SubscriptionReadiness.label(ready: true) == "Available via Mac", "ready subscription is available via the Mac")
        check(SubscriptionReadiness.label(ready: false) == "Not ready via Mac", "unready subscription is not ready via the Mac")

        if failures > 0 { exit(1) }
        print("SalesLedgerAndProvidersTests: OK")
    }
}
