import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { desktopRuntime, WorkspaceRuntimeProvider } from "../../app/runtime";
import { ChromeBridgeContextProvider, type ChromeBridge } from "../../app/chromeBridge";
import { clearImportAll, startImportAll, type Importer } from "../../importAll";
import { MarketplaceImportScreen, MarketplaceImportStatus } from "./MarketplaceImport";

const { useQuery, useMutation } = vi.hoisted(() => ({ useQuery: vi.fn(), useMutation: vi.fn() }));
vi.mock("@tanstack/react-query", () => ({ keepPreviousData: (prev: unknown) => prev, useQuery, useMutation, useQueryClient: () => ({ invalidateQueries: vi.fn() }) }));

let accounts: Record<string, unknown> = {};
beforeEach(() => {
  accounts = {};
  useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false, error: null });
  useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) => {
    if (queryKey[0] === "direct-connections") return { isPending: false, data: { accounts } };
    if (queryKey[0] === "extension-status") return { data: { connected: true } };
    if (queryKey[0] === "inventory-import") return { isSuccess: true, data: { total: 0, has_more: false, rows: [] } };
    return { data: undefined };
  });
});
afterEach(() => clearImportAll());

const screen = (marketplace: "ebay" | "etsy" | "poshmark" | "mercari" | "depop", hosted = false, bridge: ChromeBridge | null = null) => renderToStaticMarkup(
  <WorkspaceRuntimeProvider value={{ ...desktopRuntime, hosted }}>
    <ChromeBridgeContextProvider value={bridge}>
      <MarketplaceImportScreen marketplace={marketplace} onBack={vi.fn()} onOpenListing={vi.fn()} />
    </ChromeBridgeContextProvider>
  </WorkspaceRuntimeProvider>,
);

describe("Settings import screen", () => {
  it("shows only the chosen marketplace's importer under a Back button", () => {
    accounts = { ebay: { connected: true, label: "seller", connectedAt: 7 } };
    const html = screen("ebay");
    expect(html.indexOf('aria-label="Back to Connections"')).toBeGreaterThanOrEqual(0);
    expect(html.indexOf('aria-label="Back to Connections"')).toBeLessThan(html.indexOf("Import from eBay"));
    expect(html).toContain("eBay listing ID");
    expect(html).toContain("does not change or publish listings");
    expect(html).not.toContain("Etsy");
    expect(html).not.toContain("Poshmark");
  });

  it("asks to connect eBay or Etsy before importing, instead of failing to read", () => {
    accounts = { etsy: { connected: false } };
    const html = screen("etsy");
    expect(html).toContain("Connect Etsy</button>");
    expect(html).toContain("Importing never publishes or changes a listing.");
    expect(html).not.toContain("Etsy listing ID");
    accounts = { etsy: { connected: false, pending: true, authorizeUrl: "https://etsy.example/sign-in" } };
    expect(screen("etsy")).toContain("Finish signing in on the Etsy page");
  });

  it("on the web, offers to connect Chrome before reading a Chrome marketplace", () => {
    const bridge: ChromeBridge = {
      connection: { ok: false, state: "unavailable", extensionVersion: "" },
      notice: { button: "Connect Anteroom Extension", message: [] },
      connected: false, pending: false, outdated: false, busy: false, connect: vi.fn(), disconnect: vi.fn(),
    };
    const web = { ...desktopRuntime, hosted: true };
    const html = renderToStaticMarkup(
      <WorkspaceRuntimeProvider value={web}><ChromeBridgeContextProvider value={bridge}>
        <MarketplaceImportScreen marketplace="depop" onBack={vi.fn()} onOpenListing={vi.fn()} />
      </ChromeBridgeContextProvider></WorkspaceRuntimeProvider>,
    );
    expect(html).toContain("Connect Anteroom Bridge in desktop Chrome, signed in to Depop");
    expect(html).toContain("Connect Chrome</button>");
    expect(html).toContain("Depop listing link or ID");
    expect(screen("depop")).not.toContain("Connect Chrome, signed in");
    const base = useQuery.getMockImplementation()!;
    useQuery.mockImplementation((options: { queryKey: string[] }) => options.queryKey[0] === "extension-status"
      ? { data: { connected: false } } : base(options));
    expect(screen("mercari")).toContain("Connect Chrome, signed in to Mercari, to read your Mercari listings.");
  });

  it("says on the marketplace's row while Import all runs", () => {
    const importer: Importer = { candidates: () => new Promise(() => {}), importListing: vi.fn(), importNew: vi.fn() };
    startImportAll("mercari:mercari", "mercari", importer, vi.fn());
    expect(renderToStaticMarkup(<MarketplaceImportStatus marketplace="mercari" />)).toContain("Importing page 1… 0 imported");
    expect(renderToStaticMarkup(<MarketplaceImportStatus marketplace="poshmark" />)).toBe("");
  });
});
