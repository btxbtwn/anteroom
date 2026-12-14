from __future__ import annotations

import unittest

from anteroom.services import offer_preview_refusals as refusals

CHECK = "marketplace.promotion_check"
DEPOP = {"ok": False, "error": "Depop refused the request (HTTP 404).", "error_code": "rejected", "safe_to_retry": True,
         "marketplace_message": "Product not found", "preview_step": "depop-product"}
MERCARI = {"ok": False, "error": "Mercari refused the request.", "error_code": "rejected", "safe_to_retry": True,
           "marketplace_message": "Oops! Your offer can't be less than $1.00.", "preview_step": "mercari-eligibility"}
POSHMARK = {"ok": False, "error": "Poshmark refused the read.", "error_code": "rejected", "safe_to_retry": True,
            "marketplace_message": "PostRemovedError"}


class OfferPreviewRefusalsTest(unittest.TestCase):
    def test_the_observed_replies_are_recognized(self):
        self.assertEqual(refusals.recognized("depop", CHECK, "offer", DEPOP), refusals.DEPOP_NOT_FOUND)
        self.assertEqual(refusals.recognized("mercari", CHECK, "offer", MERCARI), refusals.MERCARI_REFUSED)
        self.assertEqual(refusals.recognized("poshmark", CHECK, "offer", POSHMARK), refusals.POSHMARK_REMOVED)

    def test_anything_else_is_not(self):
        cases = [
            ("depop", CHECK, "offer", {k: v for k, v in DEPOP.items() if k != "preview_step"}),
            ("depop", CHECK, "offer", {**DEPOP, "preview_step": "depop-offer-preview"}),
            ("depop", CHECK, "offer", {**DEPOP, "preview_step": "depop-account"}),
            ("depop", CHECK, "offer", {**DEPOP, "error": "Depop had a problem answering (HTTP 503)."}),
            ("depop", CHECK, "offer", {**DEPOP, "marketplace_message": "Not found"}),
            ("depop", CHECK, "offer", {**DEPOP, "error_code": "uncertain"}),
            ("depop", CHECK, "offer", {**DEPOP, "safe_to_retry": False}),
            ("depop", CHECK, "offer", {**DEPOP, "statusCode": 404}),
            ("depop", CHECK, "offer", {**DEPOP, "state": "unknown"}),
            ("depop", CHECK, "offer", {**DEPOP, "marketplace": "mercari"}),
            ("depop", CHECK, "share", DEPOP),
            ("depop", "marketplace.promote", "offer", DEPOP),
            ("mercari", CHECK, "offer", DEPOP),
            ("depop", CHECK, "offer", MERCARI),
            ("mercari", CHECK, "offer", {**MERCARI, "preview_step": "mercari-bounds"}),
            ("mercari", CHECK, "offer", {**MERCARI, "ok": True}),
            ("mercari", CHECK, "offer", {**MERCARI, "marketplace_message": "You can make an offer again in 47 hours. (once every 3 days)"}),
            ("mercari", CHECK, "offer", "Mercari refused the request."),
            # Only Poshmark's own "removed" on the post read: not another type, step, outcome or action.
            ("poshmark", CHECK, "offer", {**POSHMARK, "marketplace_message": "NotFoundError"}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "marketplace_message": "PostRemovedError: try again"}),
            ("poshmark", CHECK, "offer", {k: v for k, v in POSHMARK.items() if k != "marketplace_message"}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "error": "Poshmark refused shipping discounts."}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "error": "Poshmark had a problem answering (HTTP 503)."}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "preview_step": "poshmark-offer-shipping"}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "error_code": "rate_limited"}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "error_code": "signed_out"}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "error_code": "uncertain", "safe_to_retry": False}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "statusCode": 500}),
            ("poshmark", CHECK, "offer", {**POSHMARK, "state": "unknown"}),
            ("poshmark", CHECK, "share", POSHMARK),
            ("poshmark", CHECK, "bundle_offer", POSHMARK),
            ("poshmark", "marketplace.promote", "offer", POSHMARK),
            ("depop", CHECK, "offer", POSHMARK),
        ]
        for marketplace, operation, action, result in cases:
            with self.subTest(marketplace=marketplace, operation=operation, action=action, result=result):
                self.assertIsNone(refusals.recognized(marketplace, operation, action, result))

    def test_held_note_matches_only_the_journaled_forms(self):
        self.assertTrue(refusals.held_note(refusals.DEPOP_NOT_FOUND, None))
        self.assertTrue(refusals.held_note("Depop could not find a listing at this item's saved Depop link: Product not found",
                                           "Product not found"))
        self.assertFalse(refusals.held_note("Depop could not find a listing at this item's saved Depop link: Something else",
                                            "Product not found"))
        self.assertFalse(refusals.held_note("Depop refused the request (HTTP 404): Product not found", "Product not found"))
        self.assertFalse(refusals.held_note(None, None))

    def test_expected_unavailable_preview_guards_match_exact_read_only_replies(self):
        expected_cases = [
            ("poshmark", CHECK, "offer", "This Poshmark listing has sold or is not available."),
            ("poshmark", CHECK, "share", "This Poshmark listing has sold or is not available."),
            ("poshmark", CHECK, "offer", "This Poshmark listing is not live."),
            ("poshmark", CHECK, "share", "This Poshmark listing is not live."),
            ("depop", CHECK, "offer", "This Depop listing has sold or is not on sale."),
            ("mercari", CHECK, "offer", "This Mercari listing has sold or is not on sale."),
            ("mercari", CHECK, "offer", "Mercari says this listing cannot get an offer to likers right now."),
        ]
        for marketplace, operation, action, error in expected_cases:
            reply = {"ok": False, "error": error, "error_code": "rejected", "safe_to_retry": True}
            with self.subTest(marketplace=marketplace, action=action, error=error):
                self.assertTrue(refusals.expected_unavailable(marketplace, operation, action, reply))
                self.assertTrue(refusals.expected_preview(marketplace, operation, action, reply))

        self.assertTrue(refusals.expected_preview("depop", CHECK, "offer", DEPOP))
        self.assertTrue(refusals.expected_preview("mercari", CHECK, "offer", MERCARI))
        self.assertTrue(refusals.expected_preview("poshmark", CHECK, "offer", POSHMARK))

        depop_sold = {"ok": False, "error": "This Depop listing has sold or is not on sale.",
                      "error_code": "rejected", "safe_to_retry": True}
        rejected_cases = [
            ("depop", "marketplace.promote", "offer", depop_sold),
            ("depop", CHECK, "share", depop_sold),
            ("mercari", CHECK, "offer", depop_sold),
            ("depop", CHECK, "offer", {**depop_sold, "safe_to_retry": False}),
            ("depop", CHECK, "offer", {**depop_sold, "error_code": "uncertain"}),
            ("depop", CHECK, "offer", {**depop_sold, "marketplace_message": "unexpected"}),
            ("depop", CHECK, "offer", {**depop_sold, "state": "unknown"}),
            ("depop", CHECK, "offer", {**depop_sold, "statusCode": 404}),
            ("depop", CHECK, "offer", {**depop_sold, "errors": [{"message": "other"}]}),
            ("depop", CHECK, "offer", {**depop_sold, "error": "This Depop listing has sold or is not on sale. extra"}),
        ]
        for marketplace, operation, action, result in rejected_cases:
            with self.subTest(marketplace=marketplace, operation=operation, action=action, result=result):
                self.assertFalse(refusals.expected_unavailable(marketplace, operation, action, result))
                self.assertFalse(refusals.expected_preview(marketplace, operation, action, result))

    def test_expected_preview_refusals_log_info_at_both_layers(self):
        import asyncio
        from unittest.mock import AsyncMock, patch

        from anteroom.models.listing_promotion import ListingPromotion
        from anteroom.services import browser_bridge, listing_promotions

        cases = [
            ("mercari", "m16659129240", MERCARI),
            ("depop", "seller-missing-top-8816", DEPOP),
            ("poshmark", "6b1c486f30bbecd399d3e85d", POSHMARK),
            ("poshmark", "6b1c486f30bbecd399d3e85d", {
                "ok": False, "error": "This Poshmark listing has sold or is not available.",
                "error_code": "rejected", "safe_to_retry": True,
            }),
            ("depop", "seller-sold-jeans-6ec4", {
                "ok": False, "error": "This Depop listing has sold or is not on sale.",
                "error_code": "rejected", "safe_to_retry": True,
            }),
        ]
        for marketplace, listing_id, reply in cases:
            with self.subTest(marketplace=marketplace, error=reply["error"]):
                row = ListingPromotion(marketplace=marketplace, action="offer", batch_id="fixture", discount_percent=10)
                with (
                    patch.object(browser_bridge, "_request", AsyncMock(return_value=dict(reply))),
                    self.assertLogs("anteroom", level="INFO") as captured,
                ):
                    with self.assertRaises(listing_promotions.PromotionError):
                        asyncio.run(listing_promotions._review_remote(row, listing_id))
                relevant = [
                    r for r in captured.records
                    if r.name in ("anteroom.marketplaces", "anteroom.listing_promotions")
                ]
                self.assertEqual([r.levelname for r in relevant], ["INFO", "INFO"])
