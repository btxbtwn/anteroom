"""Code the dead-code check cannot see being called. Say who calls each one."""
# ruff: noqa

from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler
from logging import Handler

# HTMLParser calls these by name while it parses.
HTMLParser.handle_starttag
HTMLParser.handle_endtag
HTMLParser.handle_data
# BaseHTTPRequestHandler calls these by name for each request.
BaseHTTPRequestHandler.do_GET
BaseHTTPRequestHandler.log_message
# logging calls this when a handler fails.
Handler.handleError

# AppKit dispatches Anteroom Connector's NSMenu action selectors and delegate by name.
connectorOpen_
connectorPause_
connectorQuit_
menuWillOpen_
# keyring backends: keyring calls this.
delete_password

# PyJWT calls the local sandbox key provider through its virtual fetch_data method.
from jwt import PyJWKClient
PyJWKClient.fetch_data

# Alembic's forward-only history and the schema comparison tests keep these legacy
# Buyer Inbox tables in SQLAlchemy metadata after the feature was retired.
from anteroom.models.buyer_inbox import (
    BuyerInboxMessage,
    BuyerInboxOfferAction,
    BuyerInboxReply,
    BuyerInboxSource,
    BuyerInboxThread,
    BuyerOfferApproval,
    BuyerOfferRule,
    BuyerOfferRuleDecision,
)

BuyerInboxMessage
BuyerInboxOfferAction
BuyerInboxReply
BuyerInboxSource
BuyerInboxThread
BuyerOfferApproval
BuyerOfferRule
BuyerOfferRuleDecision


# SQLAlchemy's @compiles registry calls these for generated-column DDL.
sqlite_projection
postgres_projection
