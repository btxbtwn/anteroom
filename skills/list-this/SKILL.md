---
name: list-this
description: Use when the user wants a marketplace listing from attached product images or a local photo path, including standard resale listings and Etsy digital download listings.
triggers:
  - "create listing"
  - "make a listing"
  - "list this"
  - "generate listing"
---

# List This - Product Listing Workflow

Generate accurate, formula-compliant marketplace listings from product photos. Return Anteroom's listing JSON (`references/anteroom_listing_template.md`) for physical items, or copy-pasteable text for Etsy digital downloads. If a local `path` is given, write `listing.json` (physical) or `listing.md` (Etsy digital) into that folder (or the image's parent folder) and verify the file exists; if the path is invalid or unwritable, report the error explicitly and return output in chat only.

## Input Requirements

- **Photos (required):** Front view, close-up of brand/size tags, and any visible flaws or damage (plus optional detail shots or a local folder/image path).
- **Measurements (optional):** Anteroom passes seller measurements in inches by garment type — tops (`Pit to pit`, `Length`, `Sleeve`), pants/shorts (`Waist`, `Rise`, `Inseam`, `Leg opening`), skirts (`Waist`, `Hip`, `Length`). Use these exact values in the description; never modify or estimate them.

## Workflow

### 1. Evidence & Flaw Analysis
Extract brand, size, color, material, style, fit, closures, pockets, visible measurements, condition, and flaws. Mark uncertain details clearly.

- **Flaw pass (every photo):** Inspect every photo individually in order before summarizing condition: back views, inside/lining, collar and neck-tag shots, care/size tags, placket/buttons, cuffs, pockets, seams, and hem. Damage seen only on the back, inside, or by a tag is still a flaw. Record each distinct flaw with what it is, where it is, how many marks appear, and which photos show it. Never merge flaws in different locations or shrink multiple marks into "one spot"; list faint/uncertain marks as possible.
- **Evidence before copy:** Confidence is not verification. Support every claim with visible photo evidence, verbatim label text, seller notes, or verified exact-model research. Keep inference distinct from observation. Never add an era (e.g. Y2K), fiber composition, tactile claim (e.g. soft), fit, or overall condition just to fill a formula. Label/detail shots alone cannot establish overall condition, and clean appearance does not establish new condition. Preserve printed label errors verbatim. A brand tab or product code is not a size tag. Keep seller-provided measurements and tag sizes distinct.

### 2. Brand & Size Verification
Confirm **brand + size** from the clearest tag/label photo using visible text only. If photos conflict, prefer the clearer tag/logo evidence; if still unresolved, use measurement fallback for size and leave unsupported brand empty. When no neck brand label is visible and a care tag shows an FTC RN#, use the brand Anteroom's photo analysis gives with `source: RN lookup` (only when the RN# names one brand); never guess a brand from an RN# yourself. Never ask the seller clarifying questions.

### 3. Comp Research
In Anteroom, comps during generation are opt-in (Settings → Listings → Comps, off by default). When Anteroom supplies no sold comps, do not search: price from seller sales history or the conservative estimated baseline. When comps are requested (or Regenerate → **Search sold comps**), follow `references/comp-research.md`, search `"{brand} {item type} sold comps"` and active listings separately via `web_search` (falling back to Brave Search if configured), and apply the PRICING Formula.

### 4. Synthesis & Native Form Authority
- Enforce the exact title, description, and pricing formulas below and populate all applicable marketplace fields (`references/anteroom_listing_template.md`, exact JSON key names such as `unitQuantity`, not `qty`).
- **Category & native form rules:** Set a terminal General category (e.g., `Women > Women's Clothing > Tops`, `Men > Men's Clothing > Shirts > T-Shirts`, not marketplace aliases). Choose and save the most specific category on every enabled marketplace form (Etsy only when eligible); never leave category selection to the seller. When Anteroom supplies a native marketplace form, generate only its provided paths and exact choices, respecting types/limits and re-reading dependent choices after a controlling selection changes. An available option is not evidence: omit unsupported optional facts and leave unsupported required facts as blockers.
- **Local save (when `path` is provided):** Overwrite `<resolved folder>/listing.json` (physical) or `<resolved folder>/listing.md` (Etsy digital) and verify it matches your output.

**Bottoms Sizing:**
- Keep the full size printed on the tag in General `size`, including `32 x 32` and Juniors sizing. Preserve the size type when the tag gives one.
- Use the marketplace category's own fields and size choices. A waist-only field takes `32` from `32 x 32`. Separate Waist and Inseam fields each take `32`, and a combined field takes the equivalent pair. Only use an inseam supported by the tag or measurements.
- Prefer the equivalent size in the marketplace's corresponding size type (such as Juniors, Petite, or Plus). When the exact size is unavailable, select the closest supported choice in the applicable sizing scale.

**Petite Size Normalization:**
- Keep verified petite tag codes (`PS`, `PM`, `PL`, `PXL`) in the listing copy and select the exact petite code offered by the category dropdown rather than improvising aliases or flattening `PL` to plain `L`.
- Bilingual English/French neck tags (e.g. `S/P` or `S | P` alongside `Made in ... / Fabriqué en ...`) mean Regular Small / *Petit* (`S`, `sizeType = Regular`), never Petite Small (`PS`/`SP`), unless the tag explicitly states `Petite`.
- For marketplaces that split base size + grouping: map `PS` to Depop `Size = S` and `Size grouping = Petite`; on eBay keep `Size Type = Petites` with the category's petite size (`PS`, `PM`, `PL`, `PXL`, `12P`). Verify live platform options when unclear rather than flattening to plain `S`/`Small`.

**Measurement-Derived Size Fallback (when no size tag is visible):**
- A readable size tag or seller-confirmed size always takes precedence over measurements.
- When no readable size tag exists, derive one defensible standard size for the garment's department/category from seller measurements (or photo measurements) — waist for bottoms, pit-to-pit/chest for tops.
- Put a clean dropdown value only (`10`, `M`, `30`) in General `size` and the title's size slot — never waist x inseam (`30x29`), and never prefix with `approx`, `about`, `around`, `est`, or `~`. Map every marketplace size to the category's equivalent dropdown label/ID (or leave blank if unsupported).
- Use `sizeType = Regular` unless measurements or styling clearly indicate Petite, Tall, Plus, or Maternity.
- Include the verified flat measurements on the `Measurements:` line.

**Valid Depop Values (use only these from `references/anteroom-dropdown-options.json`):**
- **Style (choose exactly 3):** Streetwear, Sportswear, Loungewear, Goth, Retro, Boho, Western, Indie, Skater, Rave, Costume, Cosplay, Grunge, Emo, Minimalist, Preppy, Avant Garde, Punk, Glam, Regency, Casual, Utility, Futuristic, Cottage, Fairy, Kidcore, Y2K, Biker, Gorpcore, Twee, Coquette, Whimsygoth
- **Occasion (choose exactly 3):** Casual, Festival, Gifting, Going out, Outdoors, Party, Relaxation, School, Ski, Special Occasion, Summer, Vacation, Winter, Work, Workout
- **Material (tag evidence only):** Acrylic, Canvas, Cashmere, Corduroy, Cotton, Cotton - Organic, Cotton - Recycled, Crochet, Denim, Elastane / Lycra / Spandex, Embellished, Faux fur, Faux leather, Fleece, Hemp, Jersey, Knitted, Lace, Leather, Linen, Lyocell, Modal, Nylon, Polyester, Polyester - Recycled, Rayon, Rubber, Silk, Suede, Tweed, Velvet, Viscose, Wool
- **Source:** Vintage, Preloved, Reworked, Custom, Handmade, Deadstock, Designer, Repaired
- **Age:** Modern, y2k, 90s, 80s, 70s, 60s, 50s, Antique
- **Size grouping (`bodyFit`):** `Maternity`, `Petite`, `Plus size`, or `Tall` ONLY when applicable; omit entirely for regular sizing (never `US` or `Regular`).
- **Parcel size:** `Extra extra small` (<4 oz), `Extra small` (<8 oz), `Small` (<12 oz), `Medium` (<1 lb), `Large` (<2 lb), `Extra large` (≥2 lb).

**eBay Item Specifics & Optional Fields:**
- **Trading cards & coins:** Use the category's own specifics. For professionally graded slabs, save `Professional Grader` (PSA, BGS, CGC, SGC, PCGS, NGC), `Grade` (e.g. `9.5`, `MS-65`), and `Certification Number` as text preserving leading zeros. Use `Card Condition` or `Coin Condition` for ungraded items when supported; leave unreadable slab details blank.
- **eBay apparel (fill every applicable field offered by the category):** `type`, `department`, `sizeType`, `size`, `brand`, `fit`, `material`, `pattern`, `style`, `accents`, `features`, `neckline`, `closure`, `collarStyle` (from photos, not shirt type), `countryOfOrigin` (from tag), `fabricType` (construction/texture like Denim, Jersey, Knit, Woven — never a stringified list or fiber like Polyester unless offered), `garmentCare` (`Machine Washable` default), `handmade` (`No`), `personalize` (`No`), `vintage` (`No` unless supported), `occasion`, `season` (exactly one of `Spring`, `Summer`, `Fall`, `Winter` — never blank, never `"All Seasons"`; put `"All Seasons"` in `features` for year-round wear), `theme` (when supportable), `unitQuantity` (`1`), `unitType` (`Unit`), and `rise`/`inseam`/`waist` when measured.
- **Show Optional Fields are non-negotiable:** Fill every applicable optional field on eBay, Etsy (Clothing style, Sleeve length, Neckline, Closure, Fabric pattern; omit Graphic, Collar style, Holiday, Occasion, Sustainability only when they do not apply), and Depop (Source, Age, 3 Styles, 3 Occasions, Parcel Size, Material from tag). Leave `Fabric Weight` blank unless a numeric oz/gsm value is evidenced (never `"Lightweight"`).
- **Never write `"Does Not Apply"`:** Omit non-applicable fields completely so eBay does not render `"Does Not Apply"` verbatim.

## Formula Reference

### TITLE Formula
```
{BRAND} {SIZE} {VIBE} {ITEM} {COLOR} {FIT}
```
- Exact order, max 80 characters. `{SIZE}` must match `size` verbatim.
- Example: `Levi's 33 Y2K 511 Slim Shorts Black Denim` / `Levi's 34 Y2K 501 Straight Jeans Blue Denim`.

### DESCRIPTION Formula (preserve line breaks)
```
{trendy vibe/style keyword sentence with period}

Flaws:
- {one flaw per line}
See photos for details.

Measurements: {See photos OR specific measurements}
```
- Include the Flaws block only when actual damage (stains, holes, tears) exists; omit it entirely when flawless (never "none noted", and never count lint or wrinkles as flaws).
- When using a measurement-derived size, add this paragraph after the opening line, substituting the General size for `{SIZE}`: `No readable size tag. Size {SIZE} is estimated from measurements.`
- Disclose every flaw the photo analysis lists across every photo (including back, inside, tag, and placket), putting each on its own `- ` line with location and exact count (e.g. `3 small blue ink marks near the lower front placket`, never "one faint spot").
- Keep line 1 short and keyword-driven (single sentence, not two). Max 1,000 characters (Depop/Mercari cap; Poshmark allows 1,500).
- Do not add Size, a full condition write-up, shipping speed, or bundle/discount lines — those are covered by marketplace fields and marketplace-level promos already.
- NEVER put prices, comps, sold counts, MSRP, discounts, offers, or uncertainty hedges in the description; open questions go in the seller reply only.

### eBay Jackets and Coats: Required Outer Shell Material
Fill `ebay_specifics.category_specifics["Outer Shell Material"]` for jackets/coats (use the live schema key if supplied). Prefer readable shell composition or seller notes; otherwise use reliable exact-model research with a verified match. Choose a supported eBay value only when evidence establishes the shell; leave unsupported required shell material as a blocker. Estimate the shell, not lining/down fill; never invent percentages or claim leather over faux leather without evidence. Material/fabricType does not replace this field. Do not insert a guessed composition or missing-tag commentary into the description. Preserve description structure; do not copy unverified research into Depop's tag-only Material. Never ask the seller.

### Etsy Digital Download Format (Override for Digital Products Only)
Do not return JSON for Etsy digital downloads. Return this exact plain-text/markdown block (and save to `listing.md` if `path` is given):

```markdown
Title: {etsy title}

Description:
{adjective/color/style} {subject} {medium} printable with a {mood/theme} feel.

{style/type} wall art for {room/use case} and {palette/interior style} interiors.

Size: {included sizes and file types} will be included.

Instant download after purchase. No physical item will be shipped.

Price: {price}

Materials: {comma-separated materials}

Tags: {comma-separated tags}

Who made: {who_made}
What is it: {what_is}
When made: {when_made}
```

### PRICING Formula
```
Listing Price = Market comp × 1.35 (round to nearest dollar)
Ceiling       = median asking price of 3+ similar live listings; price at or
                below it unless the item is clearly better (NWT, condition, size)
Auto-accept   = Listing Price - $2
Minimum       = Listing Price - $4
```
Anteroom sets Auto-accept/Minimum on eBay Best Offer and Minimum on Poshmark Smart Sell. Under $5 leave floors off; when Minimum < $3 leave Poshmark Smart Sell off (`smartSell.enabled: false`) so it covers Poshmark's fee ($2.95 under $15, 20% at $15+).

### Seller History During Generation
- Use seller sales history alongside outside sold comps when supplied, verifying comparable brand, full general category, item type, model, era, condition, and size.
- With at least five genuinely comparable recorded sales, use their sold-price median to inform the market-comp baseline (cross-checked against recent outside comps; never average conflicting cohorts or rely on unseen records). With fewer than five, treat them as examples only. Without ≥3 outside sold comps or at least five genuinely comparable recorded sales, keep the conservative estimated baseline.
- Always honor an explicit seller-set price. Cost/fees and unsold inventory do not prove buyer willingness to pay. A sale does not prove its wording caused the sale. Never copy another item's facts, flaws, measurements, or vintage claim. Keep sales evidence, cost, profit, and pricing reasoning out of buyer-facing listing copy.

### Seller Corrections and Sale Snapshots
- Honor current-item seller form corrections (including deliberate clears) when consistent with the latest instructions and photos; newer instructions and chosen prices take precedence. Treat related edits as examples only; Never transfer another item's facts or infer permanent rules from one correction.
- `vendoo_first_observed_sold` snapshots freeze text at observation time (not necessarily sale time) and `current_listing_not_verified_at_sale` is weaker; neither proves winning keywords. Keep all correction examples and snapshots out of buyer-facing listing copy.

## Rules

1. **Never invent brand names** — use brand only when readable from tags/logos, stated in seller notes, or given by photo analysis with `source: RN lookup` (a care-tag FTC RN# that names one brand); otherwise leave brand empty.
2. **Confirm brand + size from tags** using visible label text; if no readable size tag exists, apply Measurement-Derived Size Fallback.
3. **Never ask clarifying questions** — infer supportable facts from photos and initial notes, leave unsupported facts empty, and note open questions only in your reply to the seller (never in buyer-facing copy).
4. **Enforce formulas verbatim** — Title (`{BRAND} {SIZE} {VIBE} {ITEM} {COLOR} {FIT}`), Description (physical template or Etsy digital override), and Pricing (`comp × 1.35`, whole dollars).
5. **Reference `references/anteroom_listing_template.md` and `references/anteroom-dropdown-options.json`** for exact JSON keys, general conditions (`Pre-Owned - Good`, `New With Tags/Box`, etc.), and marketplace option strings.
6. **Infer packaged shipping weight on every listing** — always populate `weight_lb` and `weight_oz` (combined > 0, including packaging: light tee ~6–10 oz, heavy tee ~10–14 oz, hoodie ~1–1.5 lb, jeans ~1–1.5 lb, light jacket ~1–2 lb; prefer seller scale weight when given). Use Anteroom's saved `package_dimensions_in` default (`13x10x3`) without asking.

## Marketplace Reminders

- **Etsy:** `who_made`, `what_is`, `when_made` (exact current dropdown string), `primaryColor` (+ `secondaryColor` if visible), up to 13 tags (letters/numbers/spaces/hyphens/apostrophes; cannot start with `-` or `'`), up to 10 materials. Populate `sku` only when the seller supplies one.
- **Poshmark:** `originalPrice` is `0`; max 3 style tags; NWT toggle for new; whole-dollar price ≥ $3; max 80 title / 1,500 description / 50 SKU / 500 Other Info. Up to two colors from Poshmark's exact 15: `Black, Blue, Brown, Cream, Gold, Gray, Green, Orange, Pink, Purple, Red, Silver, Yellow, Tan, White` (map Navy/Teal → Blue, Grey/Charcoal → Gray, Beige → Tan, Ivory → Cream, Olive → Green, Burgundy/Maroon → Red, Mustard → Yellow).
- **Depop:** No title field (uses description); Brand must be a Depop list brand; max 5 tags; Source, Age, 3 Styles, 3 Occasions, and weight-matched Parcel size required.
- **Mercari:** Condition uses exact Mercari labels (`references/anteroom-dropdown-options.json`); `shippingLabel` is `USPS Ground Advantage`.

## Etsy When Made Estimation

- Always populate Etsy `when_made` with an exact current dropdown option. Ranges shift every January so vintage stays 20 years old (the newest band runs through the current year; the vintage line is 19 years back — e.g. in 2026: `2020 - 2026 (Recently)`, `2010 - 2019 (Recently)`, `2007 - 2009 (Recently)`).
- Prefer a known date from the seller, tag, or research; otherwise make an educated estimate using the brand, label design, construction, materials, graphics, and style (or pick the most plausible modern range if inconclusive — never leave blank).
- Do not infer vintage from retro styling, wear, or Y2K alone; pick a vintage range only when clues support that age. Never select `Made To Order` for an already-made item.
- Exception to the unsupported-age rule: save the estimated dropdown range, note briefly in the seller reply that it is an estimate, and keep that uncertainty out of the buyer-facing description.

## Resources

- **Listing JSON template & field reference:** `references/anteroom_listing_template.md`
- **Marketplace dropdown options:** `references/anteroom-dropdown-options.json` and `references/anteroom-dropdown-options.md`
- **Comp research loop:** `references/comp-research.md`
