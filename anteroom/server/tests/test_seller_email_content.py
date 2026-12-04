"""Seller alert emails render the fields the seller opted to include."""
from __future__ import annotations


def test_html_alert_escapes_listing_text_and_links_to_the_item():
    from anteroom.services.seller_email_content import AlertCard, EmailAppearance, render_email

    message = render_email(
        "Item sold on eBay",
        "Anteroom detected your sale.",
        [AlertCard(
            title='Vintage <denim> jacket',
            detail="Cross-list sync finished.",
            conversation_id="listing & id",
            sku_and_bin="SKU DJ-014 · Bin 7",
            prices_and_profit="$48.00 sale price · $31.62 estimated profit",
            marketplace_status="Poshmark and Depop delisted",
        )],
        appearance=EmailAppearance(format="html", include_sku=True, include_prices=True,
                                   include_marketplace_status=True),
        unsubscribe_url="https://myanteroom.com/api/email-alerts/unsubscribe/example-token",
    )
    assert message.subject == "Item sold on eBay"
    assert message.html is not None
    assert "Vintage &lt;denim&gt; jacket" in message.html
    assert "Vintage <denim> jacket" in message.text
    assert "https://myanteroom.com/?listing=listing+%26+id" in message.html
    assert "SKU DJ-014" in message.html
    assert "estimated profit" in message.text
    assert "Poshmark and Depop delisted" in message.html
    assert "Unsubscribe" in message.html
    assert "https://myanteroom.com/api/email-alerts/unsubscribe/example-token" in message.text


def test_plain_text_alert_omits_fields_the_seller_turned_off():
    from anteroom.services.seller_email_content import AlertCard, EmailAppearance, render_email

    message = render_email(
        "Item sold on eBay",
        "Anteroom detected your sale.",
        [AlertCard(
            title="Vintage denim jacket",
            detail="Sale confirmed.",
            sku_and_bin="SKU DJ-014 · Bin 7",
            prices_and_profit="$48.00 sale price",
            marketplace_status="Poshmark delisted",
        )],
        appearance=EmailAppearance(format="plain", include_sku=False, include_prices=False,
                                   include_marketplace_status=False),
        unsubscribe_url="https://myanteroom.com/api/email-alerts/unsubscribe/example-token",
    )
    assert message.html is None
    assert "Vintage denim jacket" in message.text
    assert "Sale confirmed." in message.text
    assert "SKU DJ-014" not in message.text
    assert "$48.00" not in message.text
    assert "Poshmark delisted" not in message.text
    assert "Unsubscribe" in message.text
