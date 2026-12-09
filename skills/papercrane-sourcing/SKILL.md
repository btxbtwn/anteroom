---
name: papercrane-sourcing
description: Scan PaperCrane Wholesale (papercranewholesale.com) for active vintage wholesale bundles, rank them against the seller's sourced (COG > 0) Anteroom sales metrics, and inspect listing photos and videos for piece-by-piece profit audits. Use when asked to find, scan, or audit PaperCrane boxes or compare wholesale drops against Anteroom store performance.
---

# PaperCrane Sourcing

End-to-end workflow to find high-ROI wholesale boxes on `papercranewholesale.com` matched to the seller's Anteroom store data.

## Workflow (Prefer Anteroom MCP)

1. **Pull the seller's clean sourced (`COG > 0`) baseline:**
   - Call `get_sourcing_profile(range_days=90)` on the Anteroom MCP. It automatically excludes `$0 COG` personal-closet/friend sales so category and brand comps are not inflated.
   - If `get_sourcing_profile` is unavailable, fall back to `get_sales_analytics(range="90d")` and `get_labels()`, manually filtering out `$0 COG` lots.

2. **Rank active PaperCrane drops against the store:**
   - Call `search_sourcing_lots(supplier="papercrane", max_landed_per_pc=7.50, max_total=200, grades=["a", "b"], limit=15)` on the Anteroom MCP.
   - Use `new_since_hours=24` for recurring drop checks.
   - *Local fallback (only when `search_sourcing_lots` is unavailable or the catalog has not synced yet):* run [papercrane_sourcing.py](scripts/papercrane_sourcing.py):

     ```bash
     CRAWL4AI_NO_CLOUD_NOTICE=1 uv run --with crawl4ai python "$skill_dir/scripts/papercrane_sourcing.py" scan \
       --max-landed-per-pc 7.50 \
       --max-total 200 \
       --grades a,b \
       --limit 15
     ```

3. **Fetch finalist details and media (photos + videos):**
   - Pick the top 3–8 mathematically viable boxes from Step 2 and call `get_sourcing_lot(lot_id=...)` on each to retrieve its full description, landed-cost breakdown, and direct `images` / `videos` URLs.
   - If you need local 480p video proxies for visual inspection, download only the finalists with:

     ```bash
     python3 "$skill_dir/scripts/papercrane_sourcing.py" download \
       --ids <id1> <id2> <id3> \
       --out /tmp/papercrane-media
     ```

4. **Visual piece-by-piece audit:**
   - Inspect every finalist's photos and videos (`*_480p.mp4` when downloaded locally).
   - Verify actual condition vs. listed grade, count real standouts vs. mall/corporate/seasonal filler, and flag stains, heavy pilling, or misleading titles.
   - Estimate realistic gross revenue grounded in the seller's sourced (`COG > 0`) Anteroom comps, subtract marketplace fees (~23%) and estimated landed cost (base + shipping + ~3% card fee), and assign a clear verdict: **BUY**, **CONDITIONAL**, or **PASS**.

5. **Report:**
   - Present a ranked table (Box link, Base → Est. Landed, Visual Grade, Est. Gross, Est. Net Profit / ROI, Verdict) followed by concise piece-by-piece highlights for the top picks and major red flags for any passes.
