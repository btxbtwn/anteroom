# Listing JSON contract

Anteroom, the listing skills, and the extension share a listing payload. This abbreviated example shows the structure; `ebay_specifics` keys use camelCase where shown. Category-dependent fields and allowed dropdown values come from the [canonical template](../skills/list-this/references/anteroom_listing_template.md) and [listing skill](../skills/list-this/SKILL.md).

<details>
<summary>Example listing JSON</summary>

```json
{
  "title": "Levi's M Blue Cotton Crew Neck T-Shirt",
  "description": "Blue cotton crew neck T-shirt...",
  "price": 25,
  "brand": "Levi's",
  "size": "M",
  "condition": "Good",
  "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts",
  "primaryColor": "Blue",
  "sku": "TEE-001",
  "quantity": 1,
  "weight_lb": 0,
  "weight_oz": 8,
  "package_dimensions_in": "13x10x3",
  "images": ["..."],
  "ebay_specifics": {
    "type": "T-Shirt",
    "department": "Men",
    "sizeType": "Regular",
    "size": "M",
    "brand": "Levi's",
    "fit": "Regular",
    "material": "Cotton",
    "pattern": "Solid",
    "style": "Basic",
    "features": "All Seasons",
    "neckline": "Crew Neck",
    "closure": "Pullover",
    "countryOfOrigin": "United States",
    "fabricType": "Jersey",
    "garmentCare": "Machine Wash",
    "handmade": "No",
    "personalize": "No",
    "vintage": "No",
    "occasion": "Casual",
    "season": "Summer",
    "unitQuantity": "1",
    "unitType": "Unit"
  },
  "depop_specifics": {},
  "etsy_specifics": {},
  "poshmark_specifics": {}
}
```

</details>

The complete template covers marketplace-specific fields beyond this example. Listing rules belong in `skills/`; app and extension code consume that contract.


## Commands relayed to Chrome from the web

On the web, the seller's Anteroom tab carries a few fixed commands from the
hosted API to Anteroom Bridge (`services/hosted_browser_relay.py`,
`anteroom-extension/cloud-marketplace-protocol.js`). Each one is exactly
`{type, job_id, message_id, payload}`, with a 32-hex `message_id` that
`payload.request_id` repeats. The Bridge rejects anything else.

| Command | Bridge capability | `job_id` | Payload besides `request_id` | Reply |
|---|---|---|---|---|
| `marketplace.execute` | `marketplace.actions` | the job | the approved action, as on the Mac | the action's result |
| `marketplace.result` | `marketplace.actions` | the job | `operation_id`, `context` | what the action did |
| `marketplace.delete` | `marketplace.actions` | the job | the confirmed delist | the delist result |
| `job.cancel` | `marketplace.actions` | the operation | `job_id` | none awaited |
| `marketplace.sessions` | `marketplace.sessions` | `null` | none | `{ok, sessions: {marketplace: {state, expires_at, label, expiring}}}` |
| `marketplace.connect` | `marketplace.sessions` | `null` | `marketplace`, one of depop, poshmark, mercari | `{ok, signed_in, state, expires_at, label, expiring}` or `{ok: false, error}` |
| `marketplace.import.page` | `marketplace.import` | `null` | `marketplace`, one of poshmark, mercari, depop; optional `cursor` (≤300) | `{ok, rows, next_cursor}` or `{ok: false, error, error_code}` |
| `marketplace.import.listing` | `marketplace.import` | `null` | `marketplace`, as above; `listing_id` (lowercase letters, digits and dashes, ≤201) | `{ok, listing}` or `{ok: false, error, error_code}` |
| `marketplace.buyer_inbox` | `marketplace.buyer_inbox` | `null` | `marketplace` (poshmark, mercari, depop, etsy); optional `seller_region` (`CA` for Poshmark) | `{ok, threads}` or `{ok: false, error_code}` |
| `marketplace.buyer_inbox.reply` | `marketplace.buyer_inbox` | a reply job | `marketplace`, `action: "buyer_inbox_reply"`, `listing_id`, `thread_id`, `message` (≤4,000), `confirm: true`, `client_request_id`; optional Poshmark CA `seller_region` | `{ok}` or `{ok: false, error_code}` |
| `marketplace.buyer_offer_action` | `marketplace.buyer_offer_actions` | an action job | `marketplace`, `action: "buyer_offer_action"`, `decision` (accept, decline, counter), `listing_id`, `thread_id`, `offer_id`, `offer_message_id`, `offer_amount_cents`, optional `counter_amount_cents`, `currency`, `confirm: true`, `client_request_id`; optional Poshmark CA `seller_region` | `{ok, external_receipt_id}` or `{ok: false, error_code}` |

A read's `error_code` is one of `signed_out`, `challenge`, `rate_limited`,
`schema_drift` or `network`; the marketplace's own words stay in Chrome.

### Hosted shares and offers (Bridge 0.2.52)

All four commands require `marketplace.promotions`, a bounded non-null job ID,
and the matching `job_id` and `request_id` in their payload. Other fields are
rejected. Marketplace/action/listing combinations are checked: Poshmark permits
share and offer; Mercari and Depop permit offer only.

| Command | Payload besides correlation IDs | Effect |
| --- | --- | --- |
| `marketplace.promotion_check` | `marketplace`, `action`, `listing_id`; offers require integer `discount_percent` (1–99) | Reads current eligibility, price and shipping choices |
| `marketplace.like_events` | `marketplace`: poshmark or depop | Reads bounded recent likes |
| `marketplace.promotion_result` | `action_id` | Reads the Bridge's stored result; never retries |
| `marketplace.promote` | `marketplace`, `action`, `listing_id`, `action_id`, `confirm: true`, positive integer `price_cents`, nullable `offer_price_cents`, `floor_cents`, `shipping_discount_id`; shares may include `gap_ms` (4,000–30,000) | Sends one reviewed share or offer, journaled before the write |

Buyer inbox reads return buyer names, messages and offers to the server only;
the Bridge returns fixed error codes and never marketplace response text.
Replies require `confirm: true`, are journaled by the server before the one
send, and are never retried automatically. A lost reply stays unconfirmed.
Offer actions require the same confirmation and use the same journaled,
single-send rule; the server checks the saved floor and listing price before
any request leaves Anteroom.

Offers require positive integer offer and floor amounts, with offer at least
the floor. Shares require both amounts to be null. Shipping choices are null
or a bounded identifier, never a URL. The existing marketplace handlers check
ownership and current conditions again. No credentials or arbitrary requests
are accepted.
