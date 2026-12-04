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

## Purpose
Generate accurate, formula-compliant marketplace listings from product photos. Extract visual details, apply strict formatting rules, output Anteroom's listing JSON for standard listings, output copy-pasteable text for Etsy digital downloads, and persist the final result beside the source photos whenever the user provides a local path.

## Parameters

| Name | Type | Required | Description |
|------|------|----------|-------------|
| photos | array | Yes* | Product images (minimum: front, tag/label, any flaws). If `path` is provided, load the images from there. |
| measurements | string | No | User-provided measurements. Anteroom passes the measurements for the seller's selected garment type (inches): tops as `- Measurements (top): Pit to pit: 22.5"; Length: 27"; Sleeve: 9"`, pants and shorts (both under pants) as `- Measurements (pants): Waist: 16"; Rise: 11"; Inseam: 30"; Leg opening: 8"`, skirts as `- Measurements (skirt): Waist: 14"; Hip: 19"; Length: 22"`. Use these exact values in the description; do not modify or estimate them. |
| path | string | No | Local file or folder path for the product photos. If it is a folder, save `listing.json` for standard listings or `listing.md` for Etsy digital downloads there. If it is a file, save the output in that file's parent folder. |

## Input Requirements

**Required photos:**
- Front view of item
- Close-up of brand tag/label
- Any visible flaws or damage

**Path-based input:**
- A local folder path can be used instead of separately attached photos when it clearly points to the photo set for the item.
- If a single local image path is provided, treat its parent folder as the item folder for both analysis and saving.

**Optional photos:**
- Additional angles
- Detail shots
- Size tag close-up

## Returns

Returns one of the following:
- Standard and physical listings: a listing JSON object containing `title`, `description`, `price`, and marketplace-specific fields
- Etsy digital download listings: a copy-pasteable plain-text or markdown block containing the final `title`, `description`, `price`, `materials`, `tags`, and Etsy-specific fields
- `listing.json` written to the resolved local photo folder for standard listings when the user provides a local path
- `listing.md` written to the resolved local photo folder for Etsy digital download listings when the user provides a local path

### Sample Output Structure

**For the COMPLETE JSON template with all 100+ fields, see:**
`references/anteroom_listing_template.md` → Section "2. Listing JSON Structure"

**Etsy digital download output:**
```markdown
Title: {etsy title}

Description:
{etsy digital description}

Price: {price}

Materials: {comma-separated materials}

Tags: {comma-separated tags}

Who made: {who_made}
What is it: {what_is}
When made: {when_made}
```

**Note:** The listing JSON carries 100+ fields across all marketplaces. Always reference the complete template in `references/anteroom_listing_template.md` for the full field list and allowed values.

**Etsy digital download exception:** Do not return JSON for Etsy digital products. Return a copy-pasteable text block using the Etsy Digital Download Output Format.

## Side Effects

- **External network calls**: `web_search` used for comp research when the seller asked for comps
- **Read-only operations**: Analyzes images, does not modify them
- **Local file write when path is available**: Save the final result as `listing.json` for standard listings or `listing.md` for Etsy digital download listings in the resolved photo folder
- **Stateless listing logic**: Each listing generation is independent apart from the optional local file save

## Error Conditions

| Error | Cause | Resolution |
|-------|-------|------------|
| Brand unclear | Tag unreadable in photos | Infer from logos, hardware, and seller notes when supportable; otherwise leave brand empty — never ask |
| Size conflict | Extractor and Verifier disagree | Prefer the clearer tag reading; if still ambiguous use measurement fallback — never ask |
| Size tag missing | No readable size tag in photos | Follow the Measurement-Derived Size Fallback below |
| No comps found | Search returned no sold listings | Use estimated baseline; never mention it in the description |
| Missing required photos | No tag/label photo | Infer from the photos provided — never ask for more photos |
| Invalid local path | Provided path does not resolve to an item photo folder | Tell user the path could not be used and return JSON or copy-paste text in chat only |
| Unwritable local folder | Folder exists but the output file cannot be written | Surface the write failure explicitly and do not claim the save succeeded |

## Workflow (MANDATORY)

### Step 1: Extractor (image analysis)
Review all photos and extract:
- Brand, size, color, material, style
- Fit, closures, pockets
- Measurements shown in photos
- Condition, visible flaws

**Flaw pass (every photo):** Check each photo on its own for damage, in order, before summarizing condition: back views, inside and lining shots, collar and neck-tag photos, care/size tag close-ups, the placket and buttons, cuffs, pockets, seams and hem. Damage seen only in a back, inside or tag photo is still a flaw. Record each distinct flaw with what it is, where it is on the item, how many marks there are, and which photos show it. Never merge flaws in different places into one, and never shrink several marks into "one spot"; a faint or uncertain mark is listed as possible.

Mark any field as uncertain if unclear.

**Evidence before copy:** A model's confidence is not verification. Support each product claim with visible photo evidence, verbatim label text, seller instructions, or reliable exact-model research. Keep inference distinct from observation. Do not turn a tentative photo analysis into a confirmed fact. Never add an era (such as Y2K), fiber composition, tactile claim (such as soft), fit, or overall condition merely to satisfy a title or description formula. Use only supported descriptors; leave unsupported fields empty and required facts as blockers. Label/detail photos alone cannot establish overall condition, and a clean appearance does not establish new condition. Preserve printed label errors verbatim. A brand tab or product code is not a size tag. Seller-provided measurements and tag sizes must retain their distinct sources.

### Step 2: Verifier (tag confirmation)
Find clearest tag/label photo.
Confirm **brand + size** from visible text only.

If the size tag is missing, cropped out, or unreadable but the garment measurements are available, confirm the brand from the visible label and mark size as `measurement-derived` for fallback handling in the next steps.

### Step 3: Cross-check (MANDATORY)
Extractor and Verifier must agree on brand/size.
If they disagree, prefer the clearer tag/logo evidence; if still unresolved, use measurement fallback for size and leave unsupported brand empty. Never ask the seller clarifying questions.

If no readable size tag exists in the photos, skip strict size-tag agreement and derive an approximate size from the provided or visible measurements instead.

Measurement fallback rules:
- prefer the clearest waist-based sizing signal for bottoms and the clearest pit-to-pit or chest-based sizing signal for tops
- use the nearest standard marketplace size only when the measurements support a reasonable estimate
- if a standard size estimate would be too speculative, use the clean measurement size (for men's bottoms, always use the waist alone, such as `30` — never waist x inseam like `30x29`; keep verified inseam in Measurements and eBay Inseam)
- `size` and marketplace size fields must be a clean dropdown value only (`10`, `M`, `30`) — never waist x inseam (`30x29`), and never prefix with `approx`, `approximately`, `about`, `around`, `est`, or `~`

### Step 4: Comp Checker
In Anteroom, comps during generation are an opt-in the seller turns on in Settings → Listings → Comps, off by default. When Anteroom supplies no sold comps, do not search: price from the seller's recorded sales or the conservative estimated baseline below. A comps search the seller starts (Regenerate → **Search sold comps**) always runs.
Follow [Comp research](references/comp-research.md) for sold and active listing searches.
Use `web_search` with query pattern: `"{brand} {item type} sold comps"`, and search active listings separately.
Apply the PRICING Formula below.

### Step 5: Synthesis (You)
- Enforce title formula EXACTLY
- Enforce the applicable description formula EXACTLY
- Populate platform-specific fields
- For Etsy digital downloads, output a copy-pasteable text block instead of JSON
- Keep uncertainties out of the description (see rule 8)

### Step 6: Local Save (MANDATORY when path is provided)
- Resolve the save folder from the user's local path.
- If the path is a directory, use that directory.
- If the path is a file, use its parent directory.
- Write the final standard listing output to `<resolved folder>/listing.json`.
- Write the final Etsy digital download output to `<resolved folder>/listing.md`.
- Overwrite any existing file for that item so the folder keeps the latest source-of-truth draft.
- Verify the file exists and matches the output you returned before ending the task.
- If no local path was provided, return JSON for standard listings or copy-pasteable text for Etsy digital download listings in chat only.

**Men's Bottoms Sizing (MANDATORY):**
- Men's pants, jeans, shorts, and other bottoms use the waist alone — `34`, never `34x34` or `34x32`.
- Marketplace size dropdowns are waist or letter sizes. A waist x inseam value does not match, so the size field stays blank.
- Put that waist in `size`, in every marketplace size field, and in the title.
- When a real inseam is known and it is not a copy of the waist, put it on the eBay Inseam field and in Measurements. Never invent an inseam by repeating the waist.
- Women's bottoms keep their own sizing (`8`, `M`, `30`).

**Petite Size Normalization (MANDATORY):**
- Keep the raw verified tag size in the listing copy when it is a petite code such as `PS`, `PM`, `PL`, or `PXL`.
- For general size mapping, prefer the actual petite code used by the platform dropdown, such as `PS` for petite small, instead of improvising `SP` or free-typing a custom alias.
- For marketplaces that split the size into a base size plus a grouping, map petite sizes as base size plus petite grouping. Example: tag `PS` maps to Depop `Size = S` and `Size grouping = Petite`. On eBay, keep `Size Type = Petites` and select the category's matching petite size (`PS`, `PM`, `PL`, `PXL`, or numeric sizes such as `12P`). A petite large must not become plain `L`; verify that the petite code is offered by the category. Keep platform-specific size mappings when syncing the general size.
- When the exact petite mapping is unclear from the live platform options, stop and verify the options instead of flattening the size to plain `S`/`Small`.

**Measurement-Derived Size Fallback (MANDATORY when no size tag is visible):**
- A readable size tag or a size confirmed by the seller takes precedence over measurements.
- When no readable size tag exists, use the seller's measurements, or measurements read from the photos if the seller did not supply them. Choose one defensible size for the garment's department and category. Use waist for bottoms and pit-to-pit or chest for tops when available.
- Use the most defensible size expression for the item type. For men's pants, use the waist alone (`34`). Do not write waist x inseam in `size`.
- Put that clean value in General `size` and in the title's size slot. Every marketplace size must represent that same size using the category's equivalent dropdown label or ID. Leave a field blank if the marketplace has no equivalent.
- Use `sizeType = Regular` unless the measurements or garment styling clearly indicate Petite, Tall, Plus, or Maternity.
- Include the verified flat measurements on the `Measurements:` line.

**Valid Depop Values (MUST use only these):**
- **Style:** Casual, Streetwear, Vintage, Y2K, Minimalist, Sporty, Bohemian, Grunge, Preppy, Athleisure, Retro
- **Occasion:** Choose exactly 3 from the Occasion list in the **Depop Tags + Style + Parcel Sizes** section of the [listing template](references/anteroom_listing_template.md).
- **Material:** Cotton, Cotton - Organic, Cotton - Recycled, Polyester, Denim, Leather, Wool, Silk, Linen, Fleece, Velvet, Satin
- **Fit:** Skinny, Slim, Straight, Bootcut, Relaxed, Oversized, Loose, Regular, High Rise, Mid Rise, Low Rise
- **Source:** Preloved, Deadstock, Vintage, New with tags, New without tags
- **Age:** Modern, Vintage, Y2K

**Depop Specifics (ALWAYS include when supportable):**
- **Source**
- **Age**
- **Style**
- **Type**
- **Fit**
- **Material**
- **Occasion**
- **Size grouping** only when the item is petite, tall, maternity, or plus — use exactly `Maternity`, `Petite`, `Plus size`, or `Tall`. Omit this field entirely for regular sizing; never use values like `US` or `Regular`

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:969224b5c95d754b15590892c27ce824f8a8e5e16bb2447cdec09fd936f977d4 -->

**eBay item specifics by category**

For an eBay trading card or coin, use the category's own specifics. For a professionally graded item, read the slab label and save `Professional Grader` (for example PSA, BGS, CGC, SGC, PCGS or NGC), `Grade` (for example `9.5` for cards or `MS-65` for coins), and `Certification Number` as text, preserving leading zeros. Use `Card Condition` or `Coin Condition` for ungraded items when the supported condition is evident. Leave unreadable slab details blank for seller review.

For eBay apparel, populate every listed field that applies to the garment and is supported by its category. Leaving them blank causes downgraded search visibility and incomplete eBay drafts.

| Field | Value guidance |
|-------|---------------|
| **Type** | T-Shirt, Shorts, Jeans, etc. |
| **Department** | Men, Women, etc. |
| **Size Type** | Regular, Petite, Plus, etc. |
| **Size** | Match tag or measurement-derived |
| **Fit** | Slim, Regular, Relaxed, etc. |
| **Material** | Cotton, Polyester, etc. |
| **Outer Shell Material** | Required for jackets/coats; follow the Outer Shell Material rule in Formula Reference. |
| **Pattern** | Solid, Striped, Floral, Tie-Dye, etc. |
| **Style** | Casual, Graphic Tee, etc. |
| **Accents** | Visible features: Graphic Print, Logo, Embroidered, Distressed, etc. |
| **Features** | Graphic Print, Preshrunk, Tagless, Pocket, All Seasons, etc. |
| **Neckline** | Crew Neck, V-Neck, Scoop Neck, Henley, etc. |
| **Closure** | Pullover, Button, Zip, Snap, etc. |
| **Collar Style** | From the collar in the photos, not the shirt type; follow the Collar Style rule in the template's eBay Specifics. |
| **Country of Origin** | From tag: China, Haiti, Bangladesh, etc. |
| **Fabric Type** | Exact category dropdown option for construction/texture, such as Denim, Jersey, Knit, or Woven. Polyester/Spandex belong in Material unless the category explicitly offers them for Fabric Type. Never stringify a list into this single select. |
| **Garment Care** | Machine Washable (default) |
| **Handmade** | "No" (always) |
| **Personalize** | "No" (always) |
| **Vintage** | "No" (unless actually vintage) |
| **Occasion** | Casual, Workwear, Formal, etc. |
| **Season** | Exactly one of Spring, Summer, Fall, or Winter — inferred from the item (never blank, never "All Seasons" as Season). |
| **Theme** | Space, Music, Sports, etc. when supportable |
| **Unit Quantity** | "1" (always for single items) |
| **Unit Type** | "Unit" (always) |
| **Rise** | If provided in measurements |
| **Inseam** | If provided in measurements |
| **Waist** | If provided in measurements |

**For eBay apparel: Skipping any of these fields causes the eBay form to show them blank. After "Show Optional Fields", fill every applicable row — non-negotiable unless the attribute literally does not apply (then leave the row out — allowed only for MPN, UPC, Character, Theme, Strap Type, Accents, Country of Origin, Sleeve Type). Fabric Weight: leave blank unless a numeric oz/gsm value is evidenced on the tag or seller notes — never the word Lightweight (eBay rejects non-numeric values; do not invent a number). Fill Features, Neckline, Season, Fit, Pattern, Occasion, Closure, Unit Quantity, and Unit Type when the apparel category offers them and they apply. Season must be Spring/Summer/Fall/Winter. Verify they are present in `ebay_specifics` before outputting.**

**Pitfall: Etsy Show Optional Fields are also non-negotiable.** Fill Clothing style, Sleeve length, Neckline, Closure, and Fabric pattern with exact Etsy dropdown values. Leave out Graphic, Collar style, Holiday, Occasion, and Sustainability only when they literally do not apply.

**Pitfall: Depop Show Optional Fields are also non-negotiable.** Fill Source, Age, Style (exactly 3), Occasion (exactly 3), and Parcel Size. Omit Size Grouping for Regular sizing (it does not apply). Fill Material only from tag evidence. Never leave applicable optional rows blank.

**Never write "Does Not Apply".** A field that does not apply to the item stays empty — leave it out of the JSON. Anteroom records it as reviewed so it is not chased again, and blanks any "Does Not Apply" a model still writes. eBay renders the phrase verbatim as an item specific.

**For eBay apparel, Season has no "All Seasons" option.** Choose exactly one of Spring, Summer, Fall, or Winter from the garment (fabric, sleeve, type, title cues). For year-round items, put `"All Seasons"` under **Features** and still set Season to the primary wear season.

<!-- /coderabbit-ai-generated:v1 -->

**Pitfall: JSON key names must exactly match the listing contract's keys** (e.g., `unitQuantity` not `unit_quantity` or `qty`). See the JSON Field Reference in `references/anteroom_listing_template.md`.

## Formula Reference (NON-NEGOTIABLE)

### TITLE Formula
```
{BRAND} {SIZE} {VIBE} {ITEM} {COLOR} {FIT}
```
- EXACT order
- Max 80 characters
- `{SIZE}` is the `size` field verbatim — the title and the size field must never disagree
- Example: `Levi's 33 Y2K 511 Slim Shorts Black Denim`
- Men's bottoms example: `Levi's 34 Y2K 501 Straight Jeans Blue Denim`

### DESCRIPTION Formula (Line breaks MANDATORY)
```
{trendy vibe/style keyword sentence with period}

Flaws:
- {one flaw per line}
See photos for details.

Measurements: {See photos OR specific measurements}
```
- Include the Flaws block only when the item has flaws. When there are none, leave the block out entirely — never write "none noted" or any other no-flaws filler.
- When using a measurement-derived size, add this paragraph after the opening line, substituting the General size for `{SIZE}`: `No readable size tag. Size {SIZE} is estimated from measurements.`
- Put each flaw on its own line, starting with "- ". Do not run several flaws together on one line with semicolons or commas.
- Disclose every flaw the photo analysis lists, including those on the back, inside, or by a tag or the placket. Name each flaw's location and keep its count: write "3 small blue ink marks near the lower front placket", never "one faint spot". Do not drop, merge, or soften a listed flaw.
- Keep the first line short and keyword-driven (vibe, decade/trend, fit, fabric) — not two separate sentences.
- Max 1,000 characters. Mercari and Depop allow 1,000 and Poshmark allows 1,500. Depop has no title, so the description gets the full 1,000.
- Do not add Size, a full condition write-up, shipping speed, or bundle/discount lines — those are covered by marketplace fields and marketplace-level promos already.
- Do not count lint or wrinkles as flaws or mention them in the description. If those are the only visible issues, leave the Flaws block out. Continue to disclose actual damage such as stains, holes, or tears.
- NEVER include pricing details in the description: no prices, dollar amounts, comps, sold-listing counts, market or resale value, MSRP, discounts, offers, or notes about pricing confidence. Pricing belongs in the price field only.

### eBay Jackets and Coats: Required Outer Shell Material
Fill `ebay_specifics.category_specifics["Outer Shell Material"]` for jackets/coats (use the live schema key if supplied). Prefer readable shell composition or seller notes; otherwise use reliable exact-model research with a verified match. Choose a supported eBay value only when evidence establishes the shell; leave unsupported required shell material as a blocker. Estimate the shell, not lining/down fill; never invent percentages or claim leather over faux leather without evidence. Material/fabricType does not replace this field. Do not insert a guessed composition or missing-tag commentary into the description. Preserve description structure; do not copy unverified research into Depop's tag-only Material. Never ask the seller.

### Etsy Digital Download Description Formula
Use this override only when the Etsy listing is a digital product.

```
{adjective/color/style} {subject} {medium} printable with a {mood/theme} feel.

{style/type} wall art for {room/use case} and {palette/interior style} interiors.

Size: {included sizes and file types} will be included.

Instant download after purchase. No physical item will be shipped.
```
- Use this formula only for Etsy digital download listings.
- Replace the standard physical-item description block when the product is digital.
- Keep the size line focused on included file sizes and file types, such as `5x7 and 8x10 JPGs`.

### Etsy Digital Download Output Format
Use this final output structure only when the Etsy listing is a digital product.

```markdown
Title: {etsy title}

Description:
{etsy digital description}

Price: {price}

Materials: {comma-separated materials}

Tags: {comma-separated tags}

Who made: {who_made}
What is it: {what_is}
When made: {when_made}
```
- Return this as copy-pasteable plain text or markdown.
- Do not wrap Etsy digital download outputs in JSON.
- Keep the field order exactly as shown.

### PRICING Formula
```
Listing Price = Market comp × 1.35 (round to nearest dollar)
Ceiling       = median asking price of 3+ similar live listings; price at or
                below it unless the item is clearly better (NWT, condition, size)
Auto-accept   = Listing Price - $2
Minimum       = Listing Price - $4
```
Anteroom fills Auto-accept and Minimum into eBay's Best Offer (auto-accept / decline below) and Minimum into the Poshmark Smart Sell floor. Under $5 there is no floor and offers wait for the seller. Poshmark refuses a Smart Sell Lowest Price that does not cover its fee ($2.95 under $15, 20% from $15), so when Minimum is below $3 leave Poshmark Smart Sell off (`smartSell.enabled: false`).

### Seller History During Generation
- Use recent recorded sales from the seller's own inventory alongside current outside sold comps when Anteroom supplies seller history. Candidate matches share brand, full general category and condition when known; check item type, model, era, size and visible details before treating them as comparable. A category such as women's Tops can contain both tees and blouses.
- With at least five genuinely comparable recorded sales, use the seller's sold-price median to inform the market-comp baseline. The supplied medians summarize only the shown examples: use them only when those examples are comparable, never assume unseen matching records prove an exact-model price. Cross-check recent outside comps; do not blindly average conflicting cohorts or let old sales override current market evidence. With fewer than five, treat personal sales as examples only. Without three outside sold comps or five comparable personal sales, keep the conservative estimated baseline.
- Apply the PRICING Formula to the chosen baseline, preserve the current live asking ceiling, and always keep a price explicitly set by the seller. Cost and fees describe profitability; they do not prove that a buyer will pay more.
- Similar unsold inventory is a weak caution about demand and overpricing, not evidence of completed sales, a historical sell-through rate, or a reason to copy its asking prices.
- Historical titles can supply relevant vocabulary only when supported by this item's photos and seller notes. Never copy another item's brand, size, material, flaws, measurements, manufacturing date, or vintage claim. A sale does not prove its wording caused the sale. Keep sales evidence, cost, profit, and pricing reasoning out of the buyer-facing description.

### Seller Corrections and Sale Snapshots
- Anteroom supplies deliberate form edits captured before automatic normalization. Current-item corrections are seller evidence, including deliberate clears; honor them when consistent with the latest seller instructions and photos. Newer instructions and explicitly chosen prices take precedence. Related title/description edits are examples of editing choices only. Never transfer another item's facts, flaws, measurements or unsupported keywords, or infer a permanent preference from a single correction. Canonical and seller-customized formulas remain authoritative.
- A sale snapshot labeled `vendoo_first_observed_sold` freezes the remote listing when Anteroom first observes the dated sale. That may be after the actual sale: its timestamp does not verify the exact text at sale or prove that wording caused a sale. Legacy `current_listing_not_verified_at_sale` text is weaker evidence. Neither justifies a claim about winning keywords or conversion.
- Keep all correction examples and sale snapshots out of buyer-facing listing copy.

## Rules (VIOLATION = INCORRECT LISTING)

1. **NEVER invent brand names** — use brand only when readable from tags/logos or stated in seller notes; if unsupported, leave brand empty. Never ask the seller.
2. **Verifier confirmation REQUIRED for brand** and for size when a readable size tag exists
3. **Cross-check is MANDATORY** — extractor and verifier must agree when a readable size tag exists; otherwise use the measurement fallback rules
4. **If unresolved disagreement remains after measurement fallback, INFER from photos and initial seller notes** — prefer the stronger evidence and never ask clarifying questions
5. **📌 TITLE MUST MATCH FORMULA EXACTLY** — Brand Size Vibe Item Color Fit order
6. **📌 DESCRIPTION MUST MATCH THE APPLICABLE FORMULA EXACTLY** — use the physical-item template by default, or the Etsy Digital Download Description Formula for Etsy digital products
7. **Pricing MUST follow formula** (comp × 1.35, whole dollars only)
8. **Put open questions in your reply to the seller.** The buyer-facing description includes the measurement-derived size disclosure from the description template when applicable. Leave unsupported details empty.
9. **Reference anteroom_listing_template.md BEFORE generating** — structure/order priority
10. **For Etsy digital downloads, use the Etsy Digital Download Description Formula** — do not use the physical-item description template
11. **For Etsy digital downloads, return the Etsy Digital Download Output Format** — do not output JSON
12. **Infer packaged shipping weight on every listing; do not ask the seller for it** — always populate both `weight_lb` and `weight_oz` with a reasonable packaged-shipping estimate supported by the item type, size, material, photos, seller notes, and research evidence (include typical packaging). Pounds may be `0`, but the combined weight must be greater than zero. Examples: light tee/tank ~6–10 oz; heavy graphic tee ~10–14 oz; hoodie/sweatshirt ~1 lb 0–8 oz; jeans/pants ~1–1.5 lb; light jacket ~1–2 lb. Prefer seller-provided scale weight when given. Anteroom supplies `package_dimensions_in` from the seller's saved package-dimensions default (initially `13x10x3`); do not ask the seller to confirm routine apparel shipping weight or package size. Infer unread tag size/material, department, when-made era, and other product facts from photos and initial seller notes when supportable; leave unsupported facts empty — never ask.
13. **Never ask clarifying questions** — generate from the photos and notes provided up front. The seller reviews the draft; do not pause to interview them.

## Pre-Output Verification (MANDATORY)

Before outputting ANY listing, verify:

- [ ] **Reference:** `references/anteroom_listing_template.md` consulted
- [ ] **Brand confirmed:** From visible tag/label
- [ ] **Size confirmed:** From visible tag/label or defensibly derived from measurements when no readable size tag exists
- [ ] **Cross-check passed:** Extractor and verifier agree, or measurement fallback applied and documented
- [ ] **Comps checked:** web_search used when the seller asked for comps, otherwise baseline estimated
- [ ] **Title formula:** `{BRAND} {SIZE} {VIBE} {ITEM} {COLOR} {FIT}` followed EXACTLY
- [ ] **Title size matches the size field:** the same value, character for character (men's bottoms: `34`, not `34x34`)
- [ ] **Condition is a general value and is not blank** (`Pre-Owned - Good`, `New With Tags/Box`, and the other values in `references/anteroom-dropdown-options.md`)
- [ ] **Title length:** 80 characters or less
- [ ] **Physical-item description lines:** if the item is physical, use the standard description formula and preserve its required line structure
- [ ] **Etsy digital description override:** if the item is a digital Etsy product, use the Etsy Digital Download Description Formula instead of the physical-item template
- [ ] **Etsy digital line 1:** descriptive vibe sentence with period
- [ ] **Etsy digital line 3:** decor/style sentence with period
- [ ] **Etsy digital line 5:** `Size: {included sizes and file types}`
- [ ] **Etsy digital line 7:** `Instant download after purchase. No physical item will be shipped.`
- [ ] **Etsy digital output format:** if the item is a digital Etsy product, return the Etsy Digital Download Output Format as copy-pasteable text or markdown, not JSON
- [ ] **Pricing:** Listing = comp×1.35, Auto-accept = -$2, Minimum = -$4
- [ ] **No uncertainties in description:** no hedges, estimates, or unverified-detail notes in buyer-facing copy; open questions go in the reply to the seller only
- [ ] **Local save completed:** If a local path was provided, `listing.json` was written for standard listings or `listing.md` was written for Etsy digital download listings and verified
- [ ] **Main fields populated:** title, description, price, brand, condition, size, primaryColor, secondaryColor (if visible), quantity, weight_lb, weight_oz, package_dimensions_in
- [ ] **General category is terminal:** use the general category tree (`Women > Women's Clothing > Tops` for women's shirts/T-shirts; `Men > Men's Clothing > Shirts > T-Shirts` for men's T-shirts), not marketplace-only aliases such as `Shirts & Blouses`
- [ ] **Category chosen on every enabled marketplace form:** choose and save the most specific category from each marketplace's own catalog before filling its dependent fields. A General category alone does not complete the marketplace forms. Never leave category selection to the seller. If a catalog cannot be read or a category cannot be verified, keep the draft incomplete and report the blocker; never list without a category. Etsy applies only when the item is eligible.
- [ ] **Native form is authoritative:** when Anteroom supplies a native marketplace form, generate only its provided paths and exact choices, respecting its types and limits. Its live fields replace generic marketplace templates and general aliases for that marketplace. Re-read dependent choices after a controlling selection changes. An available option is not evidence: support item facts with the photos or seller notes, omit unsupported optional facts, and keep unsupported required facts as blockers. Never fill a field just because its name appears in a generic template.
- [ ] **eBay specifics populated (ALL required):** type, department, sizeType, size, brand, fit, material, pattern, style, accents, features, neckline, closure, countryOfOrigin, fabricType, garmentCare, handmade, personalize, vintage, occasion, season, theme, unitQuantity, unitType
- [ ] **eBay jackets/coats:** Outer Shell Material populated separately from material/fabricType when evidence establishes the shell (otherwise left as a blocker); no guessed composition or uncertainty commentary in the description
- [ ] **eBay specifics key names match the listing contract:** JSON keys like `features`, `neckline`, `season`, `unitQuantity`, `unitType` must use exactly these names (not aliases like `feature` or `qty`) so Anteroom can map them to the corresponding eBay item specifics
- [ ] **Petite size normalized:** petite codes such as `PS` are mapped using exact platform-supported values instead of being flattened to plain small
- [ ] **Depop specifics populated:** source, age, style (3 items), type, fit, material, occasion, and size_grouping when supportable
- [ ] **Etsy specifics populated:** who_made, what_is, when_made, materials, tags
- [ ] **Poshmark fields:** originalPrice is 0, and primaryColor/secondaryColor are colors on Poshmark's list (up to two)
- [ ] **All marketplace fields:** Reference `anteroom_listing_template.md` for complete field list

**⚠️ IF ANY BOX IS NOT CHECKED, DO NOT OUTPUT THE LISTING. FIX IT FIRST.**

### Marketplace-Specific Reminders

**eBay (Most Important):**
- Fill ALL Item Specifics for better search visibility
- Type, Department, Size, Size Type, Brand are required
- Features, Style, Theme boost discoverability

**Etsy (Required for listing):**
- who_made, what_is, when_made are MANDATORY
- `when_made` must be an exact current Etsy dropdown value from `anteroom-dropdown-options.json` (for example `2010 - 2019 (Recently)`), not `2010s` or `2010-2019`
- primaryColor must be present; secondaryColor when a second color is visible
- sku only when the seller gives one; never make one up
- Up to 13 tags, up to 10 materials
- Tags: letters, numbers, spaces, hyphens, and apostrophes only (no `#`, `/`, `&`, `%`, or other punctuation). Apostrophes and hyphens cannot start a tag.
- Non-vintage items need a year range from the current Etsy list. Those ranges move every year so vintage stays 20 years old (in 2026: `2020 - 2026 (Recently)`, `2010 - 2019 (Recently)`, `2007 - 2009 (Recently)`). Do not select Made To Order
- Vintage items need a vintage year range, and only when the age is supported

**Poshmark:**
- Original price is always 0
- 3 Style Tags maximum
- NWT toggle for new items
- Color is one of Poshmark's own, at most two: Black, Blue, Brown, Cream, Gold, Gray, Green, Orange, Pink, Purple, Red, Silver, Yellow, Tan, White
- A shade Poshmark does not list is left off the listing, so write the closest listed color: Navy and Teal are Blue, Grey and Charcoal are Gray, Beige is Tan, Ivory is Cream, Olive is Green, Burgundy and Maroon are Red, Mustard is Yellow
- Listing price is whole dollars and at least $3; Poshmark lists cents rounded to the nearest dollar
- Title is at most 80 characters, description at most 1,500, Listing SKU at most 50, Other Info at most 500

**Depop:**
- NO title field (uses description)
- Exactly 3 Style tags required
- Source and Age are required
- Brand must be a Depop list brand (not a free-text brand)
- Maximum 5 tags
- Parcel size must be an exact current Depop dropdown value: Extra extra small, Extra small, Small, Medium, Large, Extra large
- Parcel size must match the packaged weight you estimated: under 4oz Extra extra small, under 8oz Extra small, under 12oz Small, under 1lb Medium, under 2lb Large, otherwise Extra large

**Mercari:**
- Condition is required and uses Mercari labels (see `anteroom-dropdown-options.md`)
- shippingLabel must be `USPS Ground Advantage`



## Examples

### Example 1: Standard listing
**User sends:** Photos of Levi's shorts (front, tag, detail)

**Process:**
1. Extractor identifies: Levi's brand, waist 33 (tag `33W`), black denim, slim fit
2. Verifier confirms: Tag reads "Levi's 33W" → `size` is `33`
3. Cross-check: Both agree ✓
4. Comp checker finds: Similar Levi's shorts sold $18-25
5. Pricing: $22 × 1.35 = $29.70 → $30 listing, $28 auto, $26 min
6. Synthesis generates JSON with exact formulas

**Output:** Listing JSON ready to copy/paste

### Example 2: Unclear brand
**User sends:** Photos but tag is blurry

**Action:** Infer from any readable logo, hardware, or seller notes. If still unsupported, leave brand empty, keep other fields, and note the unclear brand only in your reply to the seller (never in the buyer-facing description). Do not ask.

### Example 3: Size conflict
**Extractor says:** "Size 32"
**Verifier says:** "Tag shows 33"

**Action:** Prefer the clearer tag reading (33), flag the conflict briefly in your reply to the seller if helpful (never in the buyer-facing description), and finish the listing. Do not ask.

## Etsy When Made Estimation

- Always populate Etsy `when_made` with an exact current dropdown option. An exact production date is not required to choose a date range. The ranges move every January so that vintage stays 20 years old: the newest band runs through the current year, and the vintage line is the year 19 years back. In 2029 the band under 2010 is gone, because 2010 is the first year that is not vintage.
- Prefer a known date from the seller, a tag, or research. Otherwise make an educated estimate using the brand, label design, construction, materials, graphics, and overall style. If those clues are inconclusive, choose the most plausible modern range from the offered options; never leave this required field blank merely because the date is unknown.
- Do not infer vintage status from retro styling, wear, or the word Y2K alone. Select a vintage range only when the available clues support that age. A non-vintage item still needs a year range. Never select Made To Order for an already-made item.
- Treat this as an exception to the rule against unsupported age claims: save the estimated dropdown range, explain briefly in the seller-facing reply that it is an estimate, and keep that uncertainty out of the buyer-facing description. Do not invent a precise production year or ask the seller to supply one.

## Resources

- **Mandatory reference:** `references/anteroom_listing_template.md`
- **Marketplace dropdowns (live scrape):** `references/anteroom-dropdown-options.md` — use exact condition/color/source strings per marketplace
- **Script:** `scripts/` (if any helper scripts exist)

## Notes

- Use web search for comps only when the seller asked for them (in Anteroom, the Comps setting). Anteroom uses the web search of the model that writes the listing (ChatGPT, Cursor or MiMo), and falls back to Brave Search when that search fails, times out, or returns fewer than three sold or active listings and a key is saved.
- Standard listing JSON output must be copy/paste friendly with a `json` code block
- Etsy digital download output must be copy-pasteable plain text or markdown, not JSON
- When the user provides a local path, save the final standard listing as `listing.json` or the Etsy digital download listing as `listing.md` in the resolved photo folder
- Resolve file paths to their parent folder before saving so a single image path still leaves the final output with the product photos
- Measurements format: "Waist: 17" / "Rise: 9" / "Inseam: 7"
