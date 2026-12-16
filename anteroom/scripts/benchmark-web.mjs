#!/usr/bin/env node
/**
 * Honest, reproducible Playwright web benchmark for Anteroom's slowest web pages.
 *
 * Serves the production `anteroom/dist` bundle over loopback HTTP and intercepts
 * `/api/*` requests with a deterministic 1,000-item shop payload (and real-size
 * 28,853-option Mercari brand list), measuring:
 *   1. AnalyticsPage -> Inventory analytics tab:
 *      - Initial mount DOM node count
 *      - Tab click-to-paint latency (ms)
 *      - Breakdown search keystroke-to-paint p50/p95 (ms)
 *   2. InventoryTablePage (1,000 items):
 *      - Scroll frame latency p50/p95/max (ms) across 30 scroll ticks
 *   3. ListingEditor SearchableSelect (28,853 Mercari brands):
 *      - Filter keystroke-to-paint p50/p95 (ms) across 12 keystrokes
 *
 * Usage:
 *   node anteroom/scripts/benchmark-web.mjs --save-baseline /tmp/web-before.json
 *   node anteroom/scripts/benchmark-web.mjs --verify-baseline /tmp/web-before.json
 *   node anteroom/scripts/benchmark-web.mjs --cpu-throttle 4   # slower-device proxy
 *
 * Exits 1 when cached Analytics navigation p95 exceeds 200 ms
 * (override with --analytics-p95-budget <ms> or --analytics-p95-budget 0).
 */
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ANTEROOM_DIR = path.resolve(__dirname, "..");
const DIST_DIR = process.env.ANTEROOM_DIST_DIR
  ? path.resolve(process.env.ANTEROOM_DIST_DIR)
  : path.join(ANTEROOM_DIR, "dist");
const VERSION = fs.readFileSync(path.join(ANTEROOM_DIR, "VERSION"), "utf8").trim();
const require = createRequire(path.join(ANTEROOM_DIR, "package.json"));
const { chromium } = require("playwright");

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".woff2": "font/woff2",
  ".ico": "image/x-icon",
};

function startStaticServer(rootDir) {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const reqUrl = new URL(req.url || "/", "http://127.0.0.1");
      let filePath = path.join(rootDir, reqUrl.pathname === "/" ? "index.html" : reqUrl.pathname);
      if (!filePath.startsWith(rootDir) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
        filePath = path.join(rootDir, "index.html");
      }
      const ext = path.extname(filePath);
      res.writeHead(200, { "Content-Type": MIME_TYPES[ext] || "application/octet-stream" });
      fs.createReadStream(filePath).pipe(res);
    });
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, url: `http://127.0.0.1:${addr.port}` });
    });
  });
}

function percentile(values, pct) {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.round((pct / 100) * (sorted.length - 1))));
  return sorted[idx];
}

function round2(n) {
  return Math.round(n * 100) / 100;
}

function buildFixtures(numItems = 1000) {
  const brands = [
    "Nike", "Patagonia", "Levi's", "Carhartt", "Lululemon",
    "Pendleton", "Zara", "Ralph Lauren", "The North Face", "Free People",
    "Madewell", "Anthropologie", "Adidas", "Columbia", "J.Crew",
    "Everlane", "Aritzia", "Reformation", "Vuori", "Alo Yoga",
  ];
  const garments = ["Jacket", "Hoodie", "Jeans", "Shirt", "Dress", "Sweater", "Pants", "Vest", "Cardigan", "Coat"];
  const labels = ["Fall Thrift", "Bin A", "Winter Drop", "Premium", "Estate Lot", "Clearance"];
  const markets = ["ebay", "poshmark", "mercari", "depop"];

  const conversations = [];
  const stale = [];
  const agingBuckets = [
    { label: "Under 2 weeks", listings: [], asking_value: 0 },
    { label: "2–4 weeks", listings: [], asking_value: 0 },
    { label: "1–2 months", listings: [], asking_value: 0 },
    { label: "2–3 months", listings: [], asking_value: 0 },
    { label: "Over 3 months", listings: [], asking_value: 0 },
  ];

  const baseTs = Date.parse("2026-12-01T15:00:00Z");

  for (let i = 0; i < numItems; i++) {
    const id = `conv-${String(i).padStart(4, "0")}`;
    const brand = brands[i % brands.length];
    const garment = garments[(i * 3) % garments.length];
    const title = `${brand} Vintage ${garment} #${i + 1}`;
    const status = i < 650 ? "active" : i < 900 ? "sold" : "draft";
    const price = 20 + ((i * 7) % 120);
    const daysListed = (i * 13) % 185;
    const updatedIso = new Date(baseTs - daysListed * 86400_000).toISOString();
    const directMarkets = status === "active" ? markets.slice(0, 2 + (i % 3)) : [];
    const directRecords = {};
    for (const m of directMarkets) {
      directRecords[m] = {
        state: "published",
        listing_id: `${m}-${i}`,
        listing_url: `https://example.com/${m}/${i}`,
        price,
      };
    }

    conversations.push({
      id,
      title,
      status,
      scheduled_publish_at: null,
      box_id: null,
      stock_location_id: null,
      settled_at: status === "sold" ? updatedIso : null,
      unsettled_at: null,
      created_at: updatedIso,
      updated_at: updatedIso,
      sku: i % 10 === 0 ? null : `SKU-${String(i).padStart(4, "0")}`,
      price,
      quantity: 1,
      direct_marketplaces: directMarkets,
      direct_records: directRecords,
      sold_marketplaces: status === "sold" ? [markets[i % markets.length]] : [],
      units_sold: status === "sold" ? 1 : 0,
      sold_at: status === "sold" ? updatedIso : null,
      missing_sale_data: [],
      inactive_marketplaces: [],
      price_drift: i % 11 === 0 && status === "active" ? [{ marketplace: "ebay", expected: price + 5, actual: price }] : [],
      favorite: i % 15 === 0,
      vendoo_labels: [labels[i % labels.length], labels[(i + 2) % labels.length]],
      vendoo_marketplaces: directMarkets,
      vendoo_cover_url: null,
      unsent_edits: i % 25 === 0,
      cover_photo_url: null,
    });

    if (status === "active") {
      const bucketIdx = daysListed < 14 ? 0 : daysListed < 30 ? 1 : daysListed < 60 ? 2 : daysListed < 90 ? 3 : 4;
      agingBuckets[bucketIdx].listings.push({
        conversation_id: id,
        title,
        price,
        days_listed: daysListed,
      });
      agingBuckets[bucketIdx].asking_value += price;

      if (daysListed >= 60) {
        stale.push({
          conversation_id: id,
          title,
          days_listed: daysListed,
          price,
          cost: Math.round(price * 0.25),
          lowest_price: Math.round(price * 0.4),
          discount_percent: 35,
          sale_price: Math.round(price * 0.65 * 100) / 100,
        });
      }
    }
  }

  // Build 120 realistic brand / category breakdown rows so Breakdown search has real work
  const brandGroups = Array.from({ length: 120 }, (_, i) => ({
    id: `brand-${i}`,
    label: i < brands.length ? brands[i] : `Designer Brand ${i + 1}`,
    count: Math.max(1, 25 - (i % 24)),
    revenue: 150 + (i % 30) * 45,
    profit: 80 + (i % 25) * 20,
    profit_known: Math.max(1, 20 - (i % 19)),
    fees_known: Math.max(1, 20 - (i % 19)),
    shipping_known: 10,
    revenue_known: Math.max(1, 25 - (i % 24)),
    days_known: 15,
    average_price: 42,
    median_days: 18 + (i % 30),
    margin: 54,
  }));

  const categoryGroups = Array.from({ length: 80 }, (_, i) => ({
    id: `cat-${i}`,
    label: `Apparel > Category ${i + 1}`,
    count: Math.max(1, 20 - (i % 19)),
    revenue: 120 + (i % 20) * 50,
    profit: 65 + (i % 20) * 22,
    profit_known: 12,
    fees_known: 12,
    shipping_known: 8,
    revenue_known: 14,
    days_known: 12,
    average_price: 38,
    median_days: 22,
    margin: 51,
  }));

  const analytics = {
    range: "12m",
    window_start: "2025-12-01T00:00:00+00:00",
    window_end: "2026-12-01T15:00:00+00:00",
    window_end_exclusive: "2026-12-01T15:00:00.000001+00:00",
    units_listed: 650,
    units_sold: 250,
    incomplete_sales: [],
    missing_counts: [],
    undated_sales: 0,
    periods_truncated: false,
    inventory: {
      active: 650,
      draft: 100,
      sold: 250,
      failed: 0,
      working: 0,
      asking_value: agingBuckets.reduce((s, b) => s + b.asking_value, 0),
      cost_value: 9800,
      cost_known: 520,
      stale_count: stale.length,
      stale_value: stale.reduce((s, x) => s + x.price, 0),
      undated_count: 0,
    },
    sell_through_rate: 27.8,
    sales: {
      count: 250,
      revenue: 14250,
      profit: 7620,
      profit_known: 220,
      fees_known: 220,
      shipping_known: 210,
      revenue_known: 250,
      days_known: 240,
      average_price: 57,
      median_days: 24,
      margin: 53.5,
    },
    previous: null,
    periods: Array.from({ length: 12 }, (_, m) => ({
      label: `M${m + 1}`,
      count: 18 + (m % 8),
      revenue: 900 + m * 65,
      profit: 450 + m * 32,
      profit_known: 16,
      fees_known: 16,
      shipping_known: 16,
      revenue_known: 18 + (m % 8),
      days_known: 18,
      average_price: 55,
      median_days: 21,
      margin: 50,
    })),
    marketplaces: markets.map((m, idx) => ({
      id: m,
      label: m,
      count: 60 + idx * 5,
      revenue: 3200 + idx * 400,
      profit: 1700 + idx * 200,
      profit_known: 55,
      fees_known: 55,
      shipping_known: 50,
      revenue_known: 60 + idx * 5,
      days_known: 55,
      average_price: 54,
      median_days: 22,
      margin: 53,
    })),
    categories: categoryGroups,
    brands: brandGroups,
    labels: labels.map((l, idx) => ({
      id: l,
      label: l,
      color: "blue",
      count: 35 + idx * 4,
      revenue: 1800 + idx * 250,
      profit: 950 + idx * 120,
      profit_known: 30,
      fees_known: 30,
      shipping_known: 28,
      revenue_known: 35 + idx * 4,
      days_known: 32,
      average_price: 51,
      median_days: 20,
      margin: 52,
      warnings: [],
    })),
    label_pools: [],
    price_tiers: [
      { id: "budget", label: "Under $20", count: 25, revenue: 400, profit: 180, profit_known: 22, fees_known: 22, shipping_known: 20, revenue_known: 25, days_known: 24, average_price: 16, median_days: 14, margin: 45 },
      { id: "standard", label: "$20–$34", count: 80, revenue: 2240, profit: 1120, profit_known: 72, fees_known: 72, shipping_known: 70, revenue_known: 80, days_known: 78, average_price: 28, median_days: 19, margin: 50 },
      { id: "premium", label: "$35–$59", count: 95, revenue: 4560, profit: 2450, profit_known: 88, fees_known: 88, shipping_known: 85, revenue_known: 95, days_known: 92, average_price: 48, median_days: 26, margin: 54 },
      { id: "high", label: "$60 and up", count: 50, revenue: 7050, profit: 3870, profit_known: 48, fees_known: 48, shipping_known: 45, revenue_known: 50, days_known: 48, average_price: 141, median_days: 34, margin: 55 },
    ],
    aging: agingBuckets.map((b) => ({
      label: b.label,
      count: b.listings.length,
      asking_value: b.asking_value,
      listings: b.listings,
    })),
    stale,
    stale_days: 60,
    recent: Array.from({ length: 8 }, (_, idx) => ({
      conversation_id: `conv-${String(650 + idx).padStart(4, "0")}`,
      title: `${brands[idx % brands.length]} Vintage Jacket #${idx + 1}`,
      price: 54,
      marketplace: markets[idx % markets.length],
      sold_at: "2026-11-28T12:00:00Z",
      days_listed: 19,
      event: null,
      profit: 28,
    })),
    oldest: stale.slice(0, 8).map((s) => ({
      conversation_id: s.conversation_id,
      title: s.title,
      price: s.price,
      days_listed: s.days_listed,
    })),
    ads: { spend: 0, profit: 7620, profit_after_ads: 7620, marketplaces: [] },
  };

  // Real-size 28,853 Mercari brand options (exact production catalog size)
  const mercariBrands = Array.from({ length: 28853 }, (_, i) => {
    if (i < brands.length) return brands[i];
    const prefix = ["Studio", "Atelier", "North", "Pacific", "Urban", "Heritage", "Modern", "Coastal"][i % 8];
    const core = ["Apparel", "Supply", "Wear", "Craft", "Goods", "Thread", "Line", "Label"][(i >> 3) % 8];
    return `${prefix} ${core} ${i}`;
  });

  return { conversations, analytics, mercariBrands };
}

async function installApiMocks(page, fixtures) {
  const { conversations, analytics, mercariBrands } = fixtures;
  const firstConv = conversations[0];
  let pnlRequests = 0;

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const pathname = url.pathname;
    const json = (body, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

    if (pathname === "/api/runtime") {
      return json({
        mode: "desktop",
        features: ["inventory", "listing_fields", "photos", "preferences", "bulk_actions"],
        views: ["home", "listings", "analytics", "settings", "automations", "assistant"],
        marketplace_forms: ["poshmark", "depop", "mercari", "ebay", "etsy"],
        action_marketplaces: ["ebay", "poshmark", "mercari", "depop"],
      });
    }
    if (pathname === "/api/status") {
      return json({
        version: VERSION,
        provider_configured: true,
        extension_connected: false,
        active_job_id: null,
        conversations: conversations.length,
        database_ok: true,
        packaged: false,
        chrome_available: false,
        setup_guide_dismissed: true,
      });
    }
    if (pathname === "/api/conversations") {
      return json(conversations);
    }
    const convMatch = pathname.match(/^\/api\/conversations\/([^/]+)(\/.*)?$/);
    if (convMatch) {
      const convId = convMatch[1];
      const sub = convMatch[2] || "";
      const conv = conversations.find((c) => c.id === convId) || firstConv;
      if (sub === "") return json({ ...conv, notes: "{}" });
      if (sub === "/listing") {
        return json({
          conversation_id: conv.id,
          current_revision_id: "rev-0000-1",
          listing: {
            title: conv.title,
            description: "Pre-owned jacket in great condition.",
            brand: "Nike",
            condition: "Pre-Owned - Good",
            size: "M",
            price: conv.price,
            quantity: 1,
            sku: conv.sku,
            direct_category_ids: { mercari: "1934" },
            mercari_specifics: { brand: "Nike", condition: "3" },
          },
          revision_count: 1,
          can_send: true,
          errors: [],
          warnings: [],
          etsy_eligible: false,
        });
      }
      if (sub === "/forms" || sub === "/fields" || sub === "/listing/fields" || sub === "/vendoo-api/fields") {
        return json({ ok: true, forms: [] });
      }
      if (sub === "/revisions") return json([]);
      if (sub === "/photos" || sub === "/messages" || sub === "/jobs" || sub === "/videos") return json([]);
      if (sub === "/activity") {
        return json({ has_messages: false, message_count: 0, last_message_id: null, active_job: null });
      }
      if (sub === "/marketplace-listings") return json({});
      if (sub === "/marketplace-sales") return json({ sales: [] });
      if (sub === "/native-marketplaces") {
        return json({
          marketplaces: {
            mercari: { state: "not_saved", supported: true, has_draft: false },
            poshmark: { state: "not_saved", supported: true, has_draft: false },
            ebay: { state: "not_saved", supported: true, has_draft: false },
            depop: { state: "not_saved", supported: true, has_draft: false },
          },
        });
      }
      if (sub === "/native-marketplaces/mercari/form") {
        return json({
          marketplace: "mercari",
          native: true,
          category_id: "1934",
          fields: [
            {
              key: "mercari_specifics.brand",
              path: "mercari_specifics.brand",
              label: "Brand",
              section: "Details",
              input_type: "select",
              required: false,
              selection_only: true,
              value: "Nike",
              options: mercariBrands,
              choices_verified: true,
            },
            {
              key: "mercari_specifics.title",
              path: "mercari_specifics.title",
              label: "Title",
              section: "Details",
              input_type: "text",
              required: true,
              value: conv.title,
              options: [],
            },
            {
              key: "price",
              path: "price",
              label: "Price",
              section: "Pricing",
              input_type: "number",
              required: true,
              value: String(conv.price),
              options: [],
            },
          ],
        });
      }
      return json({});
    }
    if (pathname === "/api/analytics") {
      return json(analytics);
    }
    if (pathname === "/api/analytics/overview") {
      return json({
        start: "2026-11-02",
        end: "2026-12-01",
        undated_sales: 0,
        current: { count: 25, revenue: 1400, revenue_known: 25, profit: 720, profit_known: 22, fees_known: 22, shipping_known: 20, median_days: 18, average_days: 19, days_known: 25, sell_through: 12 },
        previous: null,
        weeks: Array.from({ length: 52 }, (_, index) => ({
          start: new Date(Date.UTC(2025, 11, 29 + index * 7)).toISOString().slice(0, 10),
          count: 4 + (index % 7),
          revenue_known: 4 + (index % 7),
          revenue: 220 + (index % 7) * 55,
        })),
        weeks_truncated: false,
        marketplaces: ["ebay", "poshmark", "mercari", "depop"].map((id, index) => ({
          id,
          count: 40 + index * 8,
          revenue_known: 40 + index * 8,
          revenue: 2400 + index * 500,
        })),
      });
    }
    if (pathname === "/api/sales-ledger") {
      const sold = conversations.filter((item) => item.status === "sold").slice(0, 50);
      const rows = sold.map((item, index) => ({
        id: `sale-${index + 1}`,
        marketplace: ["ebay", "poshmark", "mercari", "depop"][index % 4],
        order_id: `ORDER-${String(index + 1).padStart(4, "0")}`,
        line_id: "1",
        listing_id: `listing-${index + 1}`,
        quantity: 1,
        order_status: "delivered",
        source: "marketplace",
        alert_state: "none",
        conversation_id: item.id,
        title: item.title,
        sold_at: "2026-11-28T12:00:00Z",
        received_at: "2026-11-28T12:00:00Z",
        financials: { currency: "USD", item_revenue: String(item.price), shipping_credit: "0", refunds: "0", fees: "8.00", shipping_cost: "4.00", item_cost: "10.00" },
        financials_stale: false,
        financial_revision: 1,
        financials_updated_at: "2026-11-28T12:00:00Z",
        order_basis: "a".repeat(64),
        net_revenue: String(item.price - 12),
        profit: String(item.price - 22),
      }));
      return json({
        rows,
        summary: { lines: rows.length, unmatched: 0, needs_review: 0, missing_records: 0, missing_counts: [], unrecorded: 0, currencies: [] },
        page: 1,
        has_more: false,
      });
    }
    if (pathname === "/api/business-expenses/profit-and-loss" || pathname === "/api/business-expenses/report") {
      pnlRequests += 1;
      return json([
        { currency: "USD", incomplete_sales: 0, lines: [{ label: "Net Profit", amount_cents: 762000 }] },
      ]);
    }
    if (pathname === "/api/analytics/etsy-not-allowed") {
      return json({ items: [] });
    }
    if (pathname === "/api/home") {
      return json({
        today: { date: "2026-12-01", timezone: "UTC", units_listed: 5, drafts_created: 2, units_sold: 3, revenue: 165, profit: 88, profit_known: 3, fees_known: 3, shipping_known: 3, shares_sent: 0, offers_sent: 0, automation_actions: 0 },
        goals: [],
        needs_attention: [],
        dismissed: [],
        resolved: [],
        counts: { active: 0, dismissed: 0, resolved: 0, by_kind: {} },
      });
    }
    if (pathname === "/api/settings/marketplaces") {
      return json({ selected: ["ebay", "poshmark", "mercari", "depop"], available: ["ebay", "poshmark", "mercari", "depop", "etsy"] });
    }
    if (pathname === "/api/settings/ui") {
      return json({ listing_names: "title", label_colors: {} });
    }
    if (pathname === "/api/settings/pricing-rules") {
      return json({ enabled: true, marketplaces: {} });
    }
    if (pathname === "/api/settings/listing-warnings") {
      return json({ missing_sku: true });
    }
    if (pathname === "/api/listing-readiness") {
      return json({ listings: {} });
    }
    if (pathname === "/api/boxes") {
      return json({ boxes: [] });
    }
    if (pathname === "/api/stock-locations") {
      return json({ locations: [] });
    }
    if (pathname.startsWith("/api/direct-connections")) {
      return json({ accounts: {} });
    }
    if (
      pathname === "/api/assistant/threads" ||
      pathname === "/api/automations" ||
      pathname === "/api/automations/approvals" ||
      pathname === "/api/errors" ||
      pathname === "/api/jobs" ||
      pathname === "/api/promotion-automations" ||
      pathname === "/api/scheduled-drafts" ||
      pathname === "/api/auto-relist/rules" ||
      pathname === "/api/auto-relist/scheduled"
    ) {
      return json([]);
    }
    if (pathname === "/api/jobs/queue") {
      return json({ jobs: [], work: [] });
    }
    if (pathname === "/api/business-expenses") {
      return json({ expenses: [], total: 0 });
    }
    if (pathname === "/api/listing-templates") {
      return json({ templates: [] });
    }
    return json({});
  });

  return { getPnlRequests: () => pnlRequests };
}

async function waitDoubleRaf(page) {
  await page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
  );
}

/**
 * Times one Analytics rail click in the page from the DOM click event until the
 * next animation frame after the Analytics tabs and weekly chart are visible.
 * Playwright command transport is excluded.
 */
async function measureAnalyticsNavigation(page) {
  await page.evaluate(() => {
    window.__analyticsNavMeasurement = new Promise((resolve, reject) => {
      const button = document.querySelector('nav[aria-label="Pages"] button[aria-label="Analytics"]');
      if (!button) {
        reject(new Error("Analytics navigation button not found"));
        return;
      }
      const visible = (element) => Boolean(element && (element.checkVisibility
        ? element.checkVisibility()
        : element.getClientRects().length > 0));
      button.addEventListener("click", () => {
        const start = performance.now();
        let tabsAt = null;
        const check = () => {
          if (performance.now() - start > 8000) {
            reject(new Error("Analytics did not become visible within 8 seconds"));
            return;
          }
          const main = document.querySelector("main");
          const tabs = main?.querySelector('[role="tablist"][aria-label="Analytics views"]');
          const chart = main?.querySelector('section[aria-label="Sales overview"] [role="list"]');
          if (tabsAt === null && visible(tabs)) tabsAt = performance.now() - start;
          if (visible(tabs) && visible(chart)) {
            const chartAt = performance.now() - start;
            resolve({
              total: performance.now() - start,
              tabs: tabsAt ?? chartAt,
              chart: chartAt,
            });
            return;
          }
          requestAnimationFrame(check);
        };
        requestAnimationFrame(check);
      }, { once: true, capture: true });
    });
  });
  await page.locator('nav[aria-label="Pages"] button[aria-label="Analytics"]').click();
  return page.evaluate(() => window.__analyticsNavMeasurement);
}

/** Wait for the app's first page reads and preloaded page code before cached navigation. */
async function waitForCachedPages(page) {
  const readPaths = ["/api/sales-ledger", "/api/analytics/overview", "/api/analytics"];
  await page.waitForFunction((paths) => {
    const resources = performance.getEntriesByType("resource").map((entry) => entry.name);
    const codeLoaded = ["AnalyticsPage", "AutomationsPage"].every((name) => resources.some((entry) => entry.includes(name)));
    return codeLoaded && paths.every((path) => window.__mockReads?.has(path));
  }, readPaths, { timeout: 20_000 }).catch(() => {});
  // Let any remaining idle page preloads finish, then measure from a quiet page.
  let lastCount = -1;
  for (let quiet = 0; quiet < 20; quiet += 1) {
    const count = await page.evaluate(() => performance.getEntriesByType("resource").length);
    if (count === lastCount) break;
    lastCount = count;
    await page.waitForTimeout(200);
  }
  await waitDoubleRaf(page);
}

async function run() {
  const args = process.argv.slice(2);
  let savePath = null;
  let verifyPath = null;
  let analyticsBudgetMs = 200;
  let cpuThrottle = 1;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--save-baseline") savePath = args[++i];
    if (args[i] === "--verify-baseline") verifyPath = args[++i];
    if (args[i] === "--analytics-p95-budget") analyticsBudgetMs = Number(args[++i]);
    if (args[i] === "--cpu-throttle") cpuThrottle = Number(args[++i]);
  }

  if (!fs.existsSync(path.join(DIST_DIR, "index.html"))) {
    console.error("Missing anteroom/dist/index.html — run `cd anteroom && npm run build` first.");
    process.exit(1);
  }

  const fixtures = buildFixtures(1000);
  const { server, url } = await startStaticServer(DIST_DIR);
  const browser = await chromium.launch({ headless: true });

  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    if (cpuThrottle > 1) {
      const cdp = await context.newCDPSession(page);
      await cdp.send("Emulation.setCPUThrottlingRate", { rate: cpuThrottle });
    }
    page.on("pageerror", (err) => console.error("[PAGEERROR]", err.stack || err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error") console.error("[CONSOLE]", msg.text());
    });
    await installApiMocks(page, fixtures);

    await page.addInitScript(() => {
      window.__mockReads = new Set();
      const originalFetch = window.fetch;
      window.fetch = async (...args) => {
        const response = await originalFetch(...args);
        try { window.__mockReads.add(new URL(String(args[0]), window.location.href).pathname); } catch {}
        return response;
      };
    });
    await page.goto(url, { waitUntil: "domcontentloaded" });
    try {
      await page.getByRole("navigation", { name: "Pages" }).waitFor({ state: "visible", timeout: 5000 });
    } catch (err) {
      console.error("[BODY]", await page.evaluate(() => document.body.innerText.slice(0, 500)));
      throw err;
    }
    await waitDoubleRaf(page);

    // -----------------------------------------------------------------------
    // 0. Cached rail navigation to Analytics (20 samples)
    // -----------------------------------------------------------------------
    await waitForCachedPages(page);
    const firstAnalyticsOpen = await measureAnalyticsNavigation(page);
    await waitDoubleRaf(page);
    const todayNav = page.locator('nav[aria-label="Pages"] button[aria-label="Today"]');
    const todayReady = page.getByRole("heading", { level: 1, name: "Today", exact: true });
    await todayNav.click();
    await todayReady.waitFor({ state: "visible", timeout: 10_000 });
    await waitDoubleRaf(page);
    const analyticsNavSamples = [];
    for (let sample = 0; sample < 20; sample += 1) {
      analyticsNavSamples.push(await measureAnalyticsNavigation(page));
      await waitDoubleRaf(page);
      await todayNav.click();
      await todayReady.waitFor({ state: "visible", timeout: 10_000 });
      await waitDoubleRaf(page);
    }
    const analyticsNavTotals = analyticsNavSamples.map((sample) => sample.total);
    const analyticsNavTabs = analyticsNavSamples.map((sample) => sample.tabs);

    // -----------------------------------------------------------------------
    // 1. AnalyticsPage -> Inventory analytics tab
    // -----------------------------------------------------------------------
    const analyticsNav = page.locator('nav[aria-label="Pages"] button[aria-label="Analytics"]');
    if (!(await analyticsNav.isVisible().catch(() => false))) {
      const dbg = await page.evaluate(() => ({
        navHtml: [...document.querySelectorAll('nav[aria-label="Pages"]')].map((n) => n.outerHTML.slice(0, 500)),
        buttons: [...document.querySelectorAll("button")].map((b) => ({ aria: b.getAttribute("aria-label"), text: b.textContent?.trim(), disabled: b.disabled })).slice(0, 25),
      }));
      console.error("DEBUG PAGE:", JSON.stringify(dbg, null, 2));
    }
    await analyticsNav.waitFor({ state: "visible", timeout: 5000 });
    await analyticsNav.click();
    await page.getByRole("tab", { name: "Inventory analytics" }).waitFor({ state: "visible", timeout: 10000 });
    await waitDoubleRaf(page);

    const invTab = page.getByRole("tab", { name: "Inventory analytics" });
    const tTab0 = await page.evaluate(() => performance.now());
    await invTab.click();
    await page.getByText("Current inventory by age").waitFor({ state: "visible" });
    await waitDoubleRaf(page);
    const analyticsClickToPaintMs = round2(await page.evaluate((t0) => performance.now() - t0, tTab0));
    const analyticsDomNodes = await page.evaluate(() => document.querySelectorAll("*").length);

    // Breakdown search keystroke-to-paint latency
    const searchInput = page.getByPlaceholder("Marketplace, category, brand or label");
    await searchInput.click();
    const searchChars = ["p", "a", "t", "a", "g", "o", "n", "i", "a", "Backspace", "Backspace", "Backspace"];
    const searchTimings = [];
    for (const key of searchChars) {
      const t0 = await page.evaluate(() => performance.now());
      await page.keyboard.press(key);
      await waitDoubleRaf(page);
      const dt = await page.evaluate((start) => performance.now() - start, t0);
      searchTimings.push(dt);
    }

    // -----------------------------------------------------------------------
    // 2. InventoryTablePage scroll frame scripting latency (1,000 items)
    // -----------------------------------------------------------------------
    const inventoryNav = page.locator('nav[aria-label="Pages"] button[aria-label="Inventory"]');
    await inventoryNav.click();
    await page.getByRole("table", { name: "Inventory" }).waitFor({ state: "visible", timeout: 10000 });
    await waitDoubleRaf(page);

    const scrollFrames = await page.evaluate(async () => {
      const scroller = document.querySelector('[role="table"][aria-label="Inventory"]');
      if (!scroller) return [];
      const timings = [];
      for (let step = 1; step <= 30; step++) {
        const t0 = performance.now();
        scroller.scrollTop = step * 350;
        await new Promise((resolve) => requestAnimationFrame(() => resolve()));
        timings.push(performance.now() - t0);
      }
      return timings;
    });

    // -----------------------------------------------------------------------
    // 3. ListingEditor SearchableSelect on 28,853 Mercari brands
    // -----------------------------------------------------------------------
    // Scroll back to top of table so item 0 is rendered, move cursor off nav rail, and open it
    await page.mouse.move(700, 400);
    await page.evaluate(() => {
      const scroller = document.querySelector('[role="table"][aria-label="Inventory"]');
      if (scroller) scroller.scrollTop = 0;
    });
    await waitDoubleRaf(page);
    await page.locator('[role="table"][aria-label="Inventory"] button[aria-label*="Open the Mercari form"]').first().click();
    const brandInput = page.locator('[data-listing-field="mercari_specifics.brand"]');
    await brandInput.waitFor({ state: "visible", timeout: 10000 });
    await waitDoubleRaf(page);

    await brandInput.click();
    await page.keyboard.press("Meta+a");
    await page.keyboard.press("Backspace");
    await waitDoubleRaf(page);

    const brandChars = ["s", "t", "u", "d", "i", "o", " ", "c", "r", "a", "f", "t"];
    const brandTimings = [];
    for (const ch of brandChars) {
      const t0 = await page.evaluate(() => performance.now());
      await page.keyboard.type(ch);
      await waitDoubleRaf(page);
      const dt = await page.evaluate((start) => performance.now() - start, t0);
      brandTimings.push(dt);
    }

    const report = {
      analytics_first_open_ms: round2(firstAnalyticsOpen.total),
      analytics_cached_nav_p50_ms: round2(percentile(analyticsNavTotals, 50)),
      analytics_cached_nav_p95_ms: round2(percentile(analyticsNavTotals, 95)),
      analytics_cached_nav_tabs_p50_ms: round2(percentile(analyticsNavTabs, 50)),
      analytics_cached_nav_tabs_p95_ms: round2(percentile(analyticsNavTabs, 95)),
      analytics_cached_nav_samples_ms: analyticsNavTotals.map(round2),
      analytics_mount_dom_nodes: analyticsDomNodes,
      analytics_tab_click_to_paint_ms: analyticsClickToPaintMs,
      analytics_breakdown_search_p50_ms: round2(percentile(searchTimings, 50)),
      analytics_breakdown_search_p95_ms: round2(percentile(searchTimings, 95)),
      inventory_scroll_frame_p50_ms: round2(percentile(scrollFrames, 50)),
      inventory_scroll_frame_p95_ms: round2(percentile(scrollFrames, 95)),
      inventory_scroll_frame_max_ms: round2(Math.max(...scrollFrames, 0)),
      searchable_select_28k_p50_ms: round2(percentile(brandTimings, 50)),
      searchable_select_28k_p95_ms: round2(percentile(brandTimings, 95)),
    };

    console.log(JSON.stringify(report, null, 2));

    if (analyticsBudgetMs > 0 && report.analytics_cached_nav_p95_ms > analyticsBudgetMs) {
      console.error(`Analytics cached navigation p95 ${report.analytics_cached_nav_p95_ms} ms exceeds ${analyticsBudgetMs} ms`);
      process.exitCode = 1;
    }

    if (savePath) {
      fs.writeFileSync(savePath, JSON.stringify(report, null, 2) + "\n");
      console.error(`Saved web baseline to ${savePath}`);
    }

    if (verifyPath) {
      const before = JSON.parse(fs.readFileSync(verifyPath, "utf8"));
      console.log("\n=== WEB BEFORE vs AFTER ===");
      for (const [k, afterVal] of Object.entries(report)) {
        if (typeof afterVal !== "number" || typeof before[k] !== "number") continue;
        const beforeVal = before[k];
        const ratio = afterVal > 0 ? round2(beforeVal / afterVal) : "inf";
        console.log(`${k.padEnd(36)} | before=${String(beforeVal).padStart(8)} | after=${String(afterVal).padStart(8)} | ${ratio}x`);
      }
    }
  } finally {
    await browser.close();
    server.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
