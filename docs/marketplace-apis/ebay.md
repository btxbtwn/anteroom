# eBay

Official API index: https://developer.ebay.com/develop/apis
OpenAPI specs: https://developer.ebay.com/develop/api/spec/<name>.json
Listing workflow: https://developer.ebay.com/api-docs/sell/inventory/overview.html
Authentication: https://developer.ebay.com/api-docs/static/oauth-tokens.html

Local contracts in `specs/`: `ebay-inventory.json`, `ebay-account.json`,
`ebay-taxonomy.json`, `ebay-metadata.json`, `ebay-fulfillment.json`, and
`ebay-media.json`. These cover the core listing, policy, category, order, and media
interfaces, not the entire eBay API portfolio. Each contract carries its own server
URL, operations, schemas, and OAuth requirements.

Inventory items and offers are separate resources. Saving inventory or creating an
offer does not authorize publishing it. Preserve the existing SKU and offer IDs
during recovery. A published listing may require different handling depending on
whether it originated in Inventory or Trading APIs; do not assume every imported
listing is an Inventory API offer.

Additional official references used by other features:

- Trading: https://developer.ebay.com/devzone/xml/docs/reference/ebay/index.html
- Marketing: https://developer.ebay.com/api-docs/sell/marketing/overview.html
- Negotiation: https://developer.ebay.com/api-docs/sell/negotiation/overview.html
- Finances: https://developer.ebay.com/api-docs/sell/finances/overview.html

Current OpenAPI specs for those and the other APIs Anteroom calls are named
`marketing_api.json`, `negotiation_api.json`, `finances_api.json`,
`analytics_api.json`, `notification_api.json`, `browse_api.json`,
`identity_api.json`, `feedback_api.json`, `message_api.json`, and
`recommendation_api.json` under the spec URL above.

Implementation: [client](../../anteroom/server/anteroom/services/ebay_client.py),
[listing lifecycle](../../anteroom/server/anteroom/services/ebay_listings.py),
[variations](../../anteroom/server/anteroom/services/ebay_variations.py).
