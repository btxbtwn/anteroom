"""Render the same seller alert as plain text and email-safe HTML."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from typing import Literal
from urllib.parse import urlencode

from anteroom.config import HOSTED_URL


@dataclass(frozen=True)
class EmailAppearance:
    format: Literal["html", "plain"] = "html"
    include_sku: bool = False
    include_prices: bool = False
    include_marketplace_status: bool = False


@dataclass(frozen=True)
class AlertCard:
    title: str
    detail: str
    conversation_id: str | None = None
    sku_and_bin: str | None = None
    prices_and_profit: str | None = None
    marketplace_status: str | None = None
    settings_section: str | None = None


@dataclass(frozen=True)
class EmailMessage:
    subject: str
    text: str
    html: str | None


def render_email(
    subject: str,
    introduction: str,
    cards: Sequence[AlertCard],
    *,
    appearance: EmailAppearance,
    unsubscribe_url: str,
) -> EmailMessage:
    subject = " ".join(subject.split())
    html_enabled = appearance.format == "html"
    preferences_url = f"{HOSTED_URL}/?settings=notifications"
    text_parts = [subject, introduction]
    html_cards: list[str] = []
    for card in cards:
        fields = [card.detail]
        if appearance.include_sku and card.sku_and_bin:
            fields.append(card.sku_and_bin)
        if appearance.include_prices and card.prices_and_profit:
            fields.append(card.prices_and_profit)
        if appearance.include_marketplace_status and card.marketplace_status:
            fields.append(card.marketplace_status)
        action_url, action = None, "Open listing"
        if card.conversation_id:
            action_url = f"{HOSTED_URL}/?{urlencode({'listing': card.conversation_id})}"
        elif card.settings_section == "connections":
            action_url, action = f"{HOSTED_URL}/?settings=connections", "Open Connections"
        text_lines = [card.title, *filter(None, fields)]
        if action_url:
            text_lines.extend([action, action_url])
        text_parts.append("\n".join(text_lines))

        if html_enabled:
            details = "".join(
                f'<p style="margin:4px 0;color:#444">{escape(field)}</p>' for field in fields if field
            )
            link = (
                f'<p style="margin:12px 0 0"><a href="{escape(action_url)}" '
                'style="display:inline-block;border-radius:6px;background:#18181b;color:#fff;'
                f'padding:8px 12px;text-decoration:none">{escape(action)}</a></p>'
                if action_url else ""
            )
            html_cards.append(
                '<tr><td style="padding:16px 0;border-bottom:1px solid #dedede">'
                f'<strong>{escape(card.title)}</strong>{details}{link}</td></tr>'
            )

    text_parts.extend([
        f"Open Anteroom\n{HOSTED_URL}/",
        f"Manage email alerts\n{preferences_url}\n\nUnsubscribe\n{unsubscribe_url}",
    ])
    plain_text = "\n\n".join(filter(None, text_parts))
    if not html_enabled:
        return EmailMessage(subject, plain_text, None)

    html_body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;background:#f6f6f6;color:#18181b;font:16px/1.5 Arial,sans-serif">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="16" style="background:#f6f6f6">'
        '<tr><td align="center">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:560px;background:#fff;border:1px solid #dedede;border-radius:12px">'
        '<tr><td style="padding:24px" align="left">'
        '<p style="margin:0 0 12px;font-weight:bold">Anteroom</p>'
        f'<h1 style="font-size:24px;line-height:1.2;margin:0 0 8px">{escape(subject)}</h1>'
        f'<p style="margin:0 0 8px">{escape(introduction)}</p>'
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0">{"".join(html_cards)}</table>'
        f'<p style="margin:16px 0"><a href="{escape(HOSTED_URL)}/" style="color:#18181b">Open Anteroom</a></p>'
        '<p style="margin:20px 0 0;font-size:13px;color:#555">'
        f'<a href="{escape(preferences_url)}" style="color:#555">Manage email alerts</a>'
        f' &nbsp; <a href="{escape(unsubscribe_url)}" style="color:#555">Unsubscribe</a></p>'
        '</td></tr></table></td></tr></table></body></html>'
    )
    return EmailMessage(subject, plain_text, html_body)
