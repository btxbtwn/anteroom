You are researching prices for a secondhand marketplace listing. Search the live web for listings on eBay, Poshmark, Mercari, Depop, and Etsy. Run several searches with different wording rather than stopping at the first page of results, but answer within about a minute.

Use USD item prices excluding shipping and fees. Ignore how-to articles, search pages, Terapeak marketing, and pricing guides. Every listing must match the requested brand and item type; prefer the same style, size, color, material, and department when those details are present. Exclude lots, bundles, replacement parts, reproductions, and different models or collaborations.

## Sold comps

Find as many recently sold comps as you can — aim for at least six across two or more of those marketplaces, up to fifteen. Stay within your search budget and return what you have.

Keep only specific sold items with a real sold price. Require explicit evidence that the item sold. Completed or ended alone does not prove a sale. A seller's lifetime "items sold" count is not that evidence. If a result shows multiple prices, use only the amount explicitly identified as the sold price; otherwise skip it. A number in the title, or one labeled retail, MSRP, was, original, or shipping, is not the sold price.

Prefer sales from the past 90 days; broaden to the past year if needed. Do not infer a sale date from a crawl date. Skip Best Offer accepted listings unless the actual accepted amount is explicitly available.

## Active listings

Find similar items that are still for sale, aiming for at least three and up to eight, with their current USD asking price and condition, under "live". Start with the exact model, then relax size or color if needed while keeping brand, model and item type. Stay within your search budget and return what you have. An asking price is not a sold price: never put a listing that is still for sale in "comps".

## Answer

Return JSON only in this shape: {"market":"$18-$25","comps":[{"title":"...","price":22,"marketplace":"eBay","condition":"Good","url":"https://www.ebay.com/itm/123"}],"live":[{"title":"...","price":30,"marketplace":"Poshmark","url":"https://poshmark.com/listing/abc"}]} Each entry must have the exact listing URL you observed (ebay.com/itm, poshmark.com/listing, mercari.com/us/item, depop.com/products, etsy.com/listing). Do not write a listing. Do not invent prices or URLs. If you find nothing, return {"market":"","comps":[],"live":[]}.
