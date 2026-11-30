import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { showSaleChange, type SalesLedgerPage, type SalesLedgerRow } from "./salesLedger";

const row = (id: string, fees: string | null) => ({ id, financials: { fees } }) as unknown as SalesLedgerRow;
const page = (rows: SalesLedgerRow[]) => ({ rows, page: 1, has_more: false }) as unknown as SalesLedgerPage;

describe("showSaleChange", () => {
  it("shows the seller's saved or removed sale in every cached page before the ledger is read again", () => {
    const client = new QueryClient();
    client.setQueryData(["sales-ledger", { q: "" }, 1], page([row("a", "1"), row("b", "2")]));
    client.setQueryData(["sales-ledger", { q: "tee" }, 1], page([row("a", "1")]));
    showSaleChange(client, { saved: row("a", "6.10") });
    expect(client.getQueryData<SalesLedgerPage>(["sales-ledger", { q: "" }, 1])?.rows.map((r) => r.financials?.fees)).toEqual(["6.10", "2"]);
    expect(client.getQueryData<SalesLedgerPage>(["sales-ledger", { q: "tee" }, 1])?.rows[0].financials?.fees).toBe("6.10");
    showSaleChange(client, { removed: "b" });
    expect(client.getQueryData<SalesLedgerPage>(["sales-ledger", { q: "" }, 1])?.rows.map((r) => r.id)).toEqual(["a"]);
  });
});
