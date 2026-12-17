import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCwIcon, SendIcon, SparklesIcon } from "lucide-react";

import { api } from "../api/client";
import type {
  BuyerInboxMessage, BuyerInboxOffer, BuyerInboxOfferAction, BuyerInboxSource, BuyerInboxThreadDetail,
  BuyerInboxThreadSummary, BuyerOfferApproval, BuyerOfferDecision, BuyerOfferRuleInput, BuyerOfferRuleView,
} from "../api/contract.gen";
import { confirmDialog } from "../ui/confirmDialog";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { Textarea } from "./ui/textarea";
import { EmptyRow, PageError, PageHeader, PageNote, Panel, WorkspacePage } from "./WorkspacePage";
import { marketplaceName } from "./marketplaceNames";

const INBOX_KEY = ["buyer-inbox"] as const;
const POLL_MS = 60_000;
const QUICK_REPLIES = [
  "Thanks for your interest! This item is still available.",
  "Yes, this is still available. Let me know if you have any questions.",
  "Thanks for the offer. I'm sorry, but I can't accept it at that price.",
];
const OFFER_ACTIONS = { accept: "Accept", decline: "Decline", counter: "Counter" } as const;

function newRequestId(): string {
  return typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`.slice(0, 32).padEnd(32, "0");
}

function offerActionFailure(errorClass: string | null | undefined): string {
  if (errorClass === "signed_out") return "The marketplace sign-in expired. Reconnect it, then try again.";
  if (errorClass === "bridge_update") return "Update Anteroom Bridge in Chrome, then try again.";
  if (errorClass === "unavailable") return "Open Anteroom in Chrome and connect Chrome, then try again.";
  if (errorClass === "rate_limited") return "The marketplace is limiting offer actions. Wait a few minutes, then check before trying again.";
  return "The marketplace refused this offer action. Check it before trying again.";
}

function money(cents: number | null | undefined, currency = "USD"): string {
  if (cents == null) return "—";
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency: currency || "USD" }).format(cents / 100);
  } catch {
    return `$${(cents / 100).toFixed(2)}`;
  }
}

function when(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value.endsWith("Z") ? value : `${value}Z`);
  if (!Number.isFinite(date.getTime())) return "";
  return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function preview(message: BuyerInboxMessage | null | undefined): string {
  if (!message) return "No messages yet";
  if (message.kind === "offer") return `Offered ${money(message.offer_amount_cents, message.currency ?? undefined)}`;
  return message.body || (message.direction === "seller" ? "You replied" : "New message");
}

function sourceLabel(source: BuyerInboxSource): string {
  if (source.state === "signed_out") return `${marketplaceName(source.marketplace)} needs to be reconnected.`;
  if (source.error_code === "bridge_update") return `Update Anteroom Bridge in Chrome to read ${marketplaceName(source.marketplace)}.`;
  if (source.state === "unavailable") return `${marketplaceName(source.marketplace)} isn't connected in Chrome right now.`;
  return `${marketplaceName(source.marketplace)} couldn't be read. Try refreshing.`;
}

function dollarsToCents(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const amount = Number(trimmed);
  if (!Number.isFinite(amount) || amount <= 0) return Number.NaN;
  return Math.round(amount * 100);
}

function centsToDollars(cents: number | null | undefined): string {
  return cents == null ? "" : (cents / 100).toFixed(2);
}

function ruleSummary(rule: BuyerOfferRuleView): string {
  if (!rule.configured || rule.counter_band_min_cents == null || rule.counter_band_max_cents == null) {
    return "Not set up yet. Add a counter band to recommend accept, counter or decline actions.";
  }
  const floor = rule.floor_cents == null
    ? "each item's saved floor"
    : `the ${money(rule.floor_cents)} shared floor`;
  const below = rule.below_band_action === "decline" ? "decline it" : "leave it unanswered";
  return `Accept at or above ${floor}; counter offers from ${money(rule.counter_band_min_cents)} to ${money(rule.counter_band_max_cents)} at the floor; below that ${below}.`;
}

function ruleExplanation(marketplace: string, floorCents: number | null, minCents: number, maxCents: number, below: string): string {
  const where = marketplaceName(marketplace);
  const floor = floorCents == null ? "each item's saved floor" : `the ${money(floorCents)} shared floor`;
  const belowText = below === "decline" ? `create a Decline approval` : "leave the offer unanswered";
  return `When you turn this rule on for ${where}: offers at or above ${floor} create an Accept approval; offers from ${money(minCents)} to ${money(maxCents)} create a Counter approval at the floor; lower offers ${belowText}. Nothing is sent to ${where} until you confirm an approval.`;
}

function rulePayload(
  floorCents: number | null, minCents: number, maxCents: number,
  below: "decline" | "leave_unanswered", enabled: boolean,
): BuyerOfferRuleInput {
  return {
    floor_cents: floorCents, counter_band_min_cents: minCents, counter_band_max_cents: maxCents,
    below_band_action: below, enabled, confirm: enabled,
  };
}

function OfferRuleCard({
  rule, busy, onSave,
}: {
  rule: BuyerOfferRuleView;
  busy: boolean;
  onSave: (marketplace: string, body: BuyerOfferRuleInput) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [floor, setFloor] = useState(centsToDollars(rule.floor_cents));
  const [bandMin, setBandMin] = useState(centsToDollars(rule.counter_band_min_cents));
  const [bandMax, setBandMax] = useState(centsToDollars(rule.counter_band_max_cents));
  const [below, setBelow] = useState<"decline" | "leave_unanswered">(rule.below_band_action ?? "decline");
  const [error, setError] = useState<string | null>(null);
  const build = (enabled: boolean): BuyerOfferRuleInput | null => {
    const floorCents = dollarsToCents(floor);
    const minCents = dollarsToCents(bandMin);
    const maxCents = dollarsToCents(bandMax);
    if (floorCents !== null && Number.isNaN(floorCents)) {
      setError("Enter a valid shared floor amount, or leave it blank to use each item's saved floor.");
      return null;
    }
    if (minCents === null || Number.isNaN(minCents) || maxCents === null || Number.isNaN(maxCents)) {
      setError("Enter a minimum and maximum offer amount for the counter band.");
      return null;
    }
    if (minCents > maxCents) {
      setError("The counter band minimum cannot be more than its maximum.");
      return null;
    }
    setError(null);
    return rulePayload(floorCents, minCents, maxCents, below, enabled);
  };
  const save = async (enabled: boolean) => {
    const body = build(enabled);
    if (!body) return;
    if (enabled) {
      const confirmed = await confirmDialog(
        ruleExplanation(
          rule.marketplace, body.floor_cents ?? null,
          body.counter_band_min_cents ?? 0, body.counter_band_max_cents ?? 0,
          body.below_band_action ?? "decline",
        ),
        { confirmLabel: rule.enabled ? "Save and keep on" : "Turn on rule", cancelLabel: "Cancel" },
      );
      if (!confirmed) return;
    }
    onSave(rule.marketplace, body);
  };
  const pause = () => {
    if (rule.counter_band_min_cents == null || rule.counter_band_max_cents == null) return;
    onSave(rule.marketplace, rulePayload(
      rule.floor_cents ?? null, rule.counter_band_min_cents, rule.counter_band_max_cents,
      rule.below_band_action ?? "decline", false,
    ));
  };
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border/60 bg-background/50 p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium">{marketplaceName(rule.marketplace)}</span>
            <Badge variant={rule.enabled ? "default" : "secondary"} size="sm">
              {rule.enabled ? "On" : rule.configured ? "Paused" : "Not set up"}
            </Badge>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">{ruleSummary(rule)}</p>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {rule.enabled ? (
            <Button type="button" variant="outline" size="sm" onClick={pause} disabled={busy}>Pause rule</Button>
          ) : null}
          <Button type="button" variant="outline" size="sm" onClick={() => setEditing((value) => !value)} disabled={busy}>
            {editing ? "Close" : rule.configured ? "Edit" : "Set up"}
          </Button>
        </div>
      </div>
      {editing ? (
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            Shared floor (optional)
            <Input
              type="number" inputMode="decimal" min="0" step="0.01" value={floor}
              onChange={(event) => setFloor(event.target.value)}
              aria-label={`${marketplaceName(rule.marketplace)} shared floor`}
              placeholder="Uses each item's saved floor"
              disabled={busy}
            />
          </label>
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            Below band behavior
            <Select
              value={below}
              onValueChange={(next) => setBelow(next as "decline" | "leave_unanswered")}
              disabled={busy}
            >
              <SelectTrigger size="sm" aria-label={`${marketplaceName(rule.marketplace)} below band behavior`}>
                <SelectValue>{below === "decline" ? "Recommend decline" : "Leave unanswered"}</SelectValue>
              </SelectTrigger>
              <SelectPopup>
                <SelectItem value="decline">Recommend decline</SelectItem>
                <SelectItem value="leave_unanswered">Leave unanswered</SelectItem>
              </SelectPopup>
            </Select>
          </label>
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            Counter band minimum offer
            <Input
              type="number" inputMode="decimal" min="0" step="0.01" value={bandMin}
              onChange={(event) => setBandMin(event.target.value)}
              aria-label={`${marketplaceName(rule.marketplace)} counter band minimum`}
              disabled={busy}
            />
          </label>
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            Counter band maximum offer
            <Input
              type="number" inputMode="decimal" min="0" step="0.01" value={bandMax}
              onChange={(event) => setBandMax(event.target.value)}
              aria-label={`${marketplaceName(rule.marketplace)} counter band maximum`}
              disabled={busy}
            />
          </label>
          <div className="sm:col-span-2">
            <PageNote>{ruleExplanation(
              rule.marketplace,
              dollarsToCents(floor) != null && !Number.isNaN(dollarsToCents(floor)) ? dollarsToCents(floor) : null,
              dollarsToCents(bandMin) != null && !Number.isNaN(dollarsToCents(bandMin)) ? dollarsToCents(bandMin)! : 0,
              dollarsToCents(bandMax) != null && !Number.isNaN(dollarsToCents(bandMax)) ? dollarsToCents(bandMax)! : 0,
              below,
            )}</PageNote>
          </div>
          {error ? <p role="alert" className="text-xs text-destructive sm:col-span-2">{error}</p> : null}
          <div className="flex flex-wrap gap-1.5 sm:col-span-2">
            <Button type="button" variant="outline" size="sm" onClick={() => { void save(false); }} disabled={busy}>
              Save paused
            </Button>
            <Button type="button" size="sm" onClick={() => { void save(true); }} disabled={busy}>
              {rule.enabled ? "Save and keep on" : "Save and turn on"}
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={() => setEditing(false)} disabled={busy}>
              Cancel
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function decisionText(decision: BuyerOfferDecision): string {
  const label = decision.recommendation === "accept"
    ? "Accept"
    : decision.recommendation === "counter"
      ? `Counter at ${money(decision.counter_amount_cents, decision.currency)}`
      : decision.recommendation === "decline"
        ? "Decline"
        : decision.recommendation === "leave_unanswered"
          ? "Leave unanswered"
          : "No action";
  return `Rule: ${label}${decision.detail ? ` — ${decision.detail}` : ""}`;
}

function approvalConfirmation(approval: BuyerOfferApproval): string {
  const where = marketplaceName(approval.marketplace);
  const item = approval.title || "this item";
  const offer = money(approval.offer_amount_cents, approval.currency);
  if (approval.action === "counter") {
    return `Counter the buyer's ${offer} offer on ${where} for "${item}" with ${money(approval.counter_amount_cents, approval.currency)}?`;
  }
  if (approval.action === "accept") {
    return `Accept the buyer's ${offer} offer on ${where} for "${item}"? Anteroom records the sale when ${where} reports it; it does not mark the item sold manually.`;
  }
  return `Decline the buyer's ${offer} offer on ${where} for "${item}"?`;
}

function approvalActionLabel(approval: BuyerOfferApproval): string {
  if (approval.action === "counter") return `Approve counter ${money(approval.counter_amount_cents, approval.currency)}`;
  return approval.action === "accept" ? "Approve accept" : "Approve decline";
}

function OfferCard({
  offer, marketplace, actions, decision, counterOpen, counterDollars, disabled,
  onCounterDollars, onAction, onCounterCancel,
}: {
  offer: BuyerInboxOffer;
  marketplace: string;
  actions: BuyerInboxOfferAction[];
  decision?: BuyerOfferDecision | null;
  counterOpen: boolean;
  counterDollars: string;
  disabled: boolean;
  onCounterDollars: (value: string) => void;
  onAction: (action: "accept" | "decline" | "counter") => void;
  onCounterCancel: () => void;
}) {
  const latest = actions.length ? actions[actions.length - 1] : null;
  const blocking = latest !== null && ["pending", "sent", "unconfirmed"].includes(latest.status);
  const statusText = latest === null
    ? null
    : latest.status === "sent"
      ? latest.action === "counter"
        ? `Countered at ${money(latest.counter_amount_cents, latest.currency ?? undefined)} on ${marketplaceName(marketplace)}.`
        : `Offer ${latest.action === "accept" ? "accepted" : "declined"} on ${marketplaceName(marketplace)}.`
      : latest.status === "unconfirmed"
        ? `${OFFER_ACTIONS[latest.action as keyof typeof OFFER_ACTIONS]} unconfirmed — check ${marketplaceName(marketplace)} before acting again.`
        : latest.status === "failed"
          ? `Offer action not sent: ${offerActionFailure(latest.error_class)}`
          : `Sending ${OFFER_ACTIONS[latest.action as keyof typeof OFFER_ACTIONS].toLowerCase()} to ${marketplaceName(marketplace)}…`;
  return (
    <div className="mt-2 grid gap-1.5 rounded-lg border border-border/60 bg-background/60 p-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-foreground">Offer {money(offer.offer_amount_cents, offer.currency)}</span>
        {offer.below_floor ? <Badge variant="destructive" size="sm">Below your floor</Badge> : null}
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-3">
        <div><dt className="text-muted-foreground">Asking price</dt><dd>{money(offer.listing_price_cents, offer.currency)}</dd></div>
        <div><dt className="text-muted-foreground">Your floor</dt><dd>{money(offer.floor_cents, offer.currency)}</dd></div>
        <div><dt className="text-muted-foreground">Estimated fees</dt><dd>-{money(offer.estimated_fees_cents, offer.currency)}</dd></div>
        <div><dt className="text-muted-foreground">Estimated net</dt><dd>{money(offer.estimated_net_cents, offer.currency)}</dd></div>
        <div>
          <dt className="text-muted-foreground">Estimated profit</dt>
          <dd>{offer.cost_cents == null ? "Cost unknown" : money(offer.estimated_profit_cents, offer.currency)}</dd>
        </div>
        <div><dt className="text-muted-foreground">Your cost</dt><dd>{offer.cost_cents == null ? "Not recorded" : money(offer.cost_cents, offer.currency)}</dd></div>
      </dl>
      <PageNote>Fees are a typical estimate for {marketplaceName(marketplace)}; check the marketplace for the final payout.</PageNote>
      {decision ? <PageNote>{decisionText(decision)}</PageNote> : null}
      {statusText ? (
        <p role="status" className={latest?.status === "failed" || latest?.status === "unconfirmed" ? "text-warning-foreground" : "text-foreground"}>
          {statusText}
        </p>
      ) : null}
      {!blocking && !counterOpen ? (
        <div className="flex flex-wrap items-center gap-1.5">
          <Button type="button" size="sm" onClick={() => onAction("accept")} disabled={disabled || !offer.can_accept}>
            Accept
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={() => onAction("decline")} disabled={disabled || !offer.can_decline}>
            Decline
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={() => onAction("counter")} disabled={disabled || !offer.can_counter}>
            Counter
          </Button>
        </div>
      ) : null}
      {!blocking && offer.action_note ? <PageNote>{offer.action_note}</PageNote> : null}
      {counterOpen ? (
        <div className="flex flex-col gap-2 rounded-lg border border-border/60 bg-card/50 p-2.5">
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            Counter amount
            <Input
              type="number"
              inputMode="decimal"
              min={offer.counter_min_cents == null ? undefined : offer.counter_min_cents / 100}
              max={offer.counter_max_cents == null ? undefined : offer.counter_max_cents / 100}
              step="0.01"
              value={counterDollars}
              onChange={(event) => onCounterDollars(event.target.value)}
              aria-label="Counter amount"
              disabled={disabled}
            />
          </label>
          <PageNote>
            Must be at least {money(offer.counter_min_cents, offer.currency)}
            {offer.counter_max_cents == null ? "" : ` and no more than ${money(offer.counter_max_cents, offer.currency)}`}.
          </PageNote>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button type="button" size="sm" onClick={() => onAction("counter")} disabled={disabled || !counterDollars.trim()}>
              Send counter
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={onCounterCancel} disabled={disabled}>
              Cancel
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function ThreadDetailView({
  detail, onOpenListing, onReplied,
}: {
  detail: BuyerInboxThreadDetail;
  onOpenListing?: (id: string) => void;
  onReplied: () => void;
}) {
  const client = useQueryClient();
  const [reply, setReply] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [counterFor, setCounterFor] = useState<string | null>(null);
  const [counterDollars, setCounterDollars] = useState("");
  const thread = detail.thread;
  const draftMutation = useMutation({
    mutationFn: () => api.buyerInbox.draft(thread.id, { tone: "friendly" }),
    onSuccess: (result) => { setReply(result.draft); setError(null); setNotice("Draft ready. Review it before sending."); },
    onError: (failure) => setError(failure instanceof Error ? failure.message : "Couldn't draft a reply."),
  });
  const replyMutation = useMutation({
    mutationFn: (message: string) => {
      return api.buyerInbox.reply(thread.id, { message, client_request_id: newRequestId(), confirm: true });
    },
    onMutate: () => { setError(null); setNotice(null); },
    onSuccess: async (result) => {
      if (result.status === "sent") {
        setReply("");
        setNotice("Reply sent.");
      } else if (result.status === "unconfirmed") {
        setNotice("The marketplace didn't confirm the reply. Check the marketplace before sending again.");
      } else if (result.status === "failed") {
        setError(result.error_class === "signed_out"
          ? "The marketplace sign-in expired. Reconnect it, then try again."
          : result.error_class === "bridge_update"
            ? "Update Anteroom Bridge in Chrome, then try again."
            : result.error_class === "unavailable"
              ? "Open Anteroom in Chrome and connect Chrome, then try again."
          : "The marketplace refused the reply. Check it and try again.");
      } else {
        setNotice("Reply is still being sent.");
      }
      await client.invalidateQueries({ queryKey: INBOX_KEY });
      onReplied();
      if (result.status === "sent") setReply("");
    },
    onError: (failure) => {
      const message = failure instanceof Error ? failure.message : "Couldn't send the reply.";
      setError(message);
      if (/confirm/i.test(message)) setNotice(null);
      else setNotice("The reply may have been sent. Check the marketplace before sending again.");
    },
  });
  const offerActionMutation = useMutation({
    mutationFn: (vars: { messageId: string; action: "accept" | "decline" | "counter"; counterCents?: number }) =>
      api.buyerInbox.respondOffer(thread.id, vars.messageId, {
        action: vars.action,
        counter_amount_cents: vars.action === "counter" ? vars.counterCents ?? null : null,
        client_request_id: newRequestId(),
        confirm: true,
      }),
    onMutate: () => { setActionError(null); setActionNotice(null); },
    onSuccess: async (result) => {
      const performed = result.action;
      if (performed.status === "sent") {
        setActionNotice(performed.action === "counter"
          ? `Counter sent on ${marketplaceName(thread.marketplace)}.`
          : `Offer ${performed.action === "accept" ? "accepted" : "declined"} on ${marketplaceName(thread.marketplace)}.`);
        setCounterFor(null);
        setCounterDollars("");
      } else if (performed.status === "unconfirmed") {
        setActionNotice("The marketplace didn't confirm this offer action. Check the marketplace before acting again.");
        setCounterFor(null);
      } else if (performed.status === "failed") {
        setActionError(offerActionFailure(performed.error_class));
        setCounterFor(null);
      } else {
        setActionNotice("Offer action is still being sent.");
      }
      await client.invalidateQueries({ queryKey: INBOX_KEY });
      onReplied();
    },
    onError: (failure) => {
      const message = failure instanceof Error ? failure.message : "Couldn't send this offer action.";
      setActionError(message);
      setActionNotice("The action may have been sent. Check the marketplace before acting again.");
    },
  });
  const askOfferAction = async (
    message: BuyerInboxMessage, action: "accept" | "decline" | "counter",
  ) => {
    const offer = message.offer;
    if (!offer) return;
    setActionError(null);
    const buyer = thread.buyer || "the buyer";
    const where = marketplaceName(thread.marketplace);
    if (action === "counter") {
      const dollars = Number(counterDollars);
      if (!Number.isFinite(dollars) || dollars <= 0) {
        setActionError("Enter a valid counter amount.");
        return;
      }
      const cents = Math.round(dollars * 100);
      if (offer.counter_min_cents != null && cents < offer.counter_min_cents) {
        setActionError(`Counter must be at least ${money(offer.counter_min_cents, offer.currency)}.`);
        return;
      }
      if (offer.counter_max_cents != null && cents > offer.counter_max_cents) {
        setActionError(`Counter cannot be more than ${money(offer.counter_max_cents, offer.currency)}.`);
        return;
      }
      if (cents <= offer.offer_amount_cents) {
        setActionError("Counter must be more than the buyer's offer.");
        return;
      }
      const confirmed = await confirmDialog(
        `Counter ${buyer}'s ${money(offer.offer_amount_cents, offer.currency)} offer on ${where} for "${detail.listing.title}" with ${money(cents, offer.currency)}?`,
        { confirmLabel: "Send counter", cancelLabel: "Cancel" },
      );
      if (confirmed) offerActionMutation.mutate({ messageId: message.id, action, counterCents: cents });
      return;
    }
    const confirmed = await confirmDialog(
      action === "accept"
        ? `Accept ${buyer}'s ${money(offer.offer_amount_cents, offer.currency)} offer on ${where} for "${detail.listing.title}"? Anteroom records the sale when ${where} reports it; it does not mark the item sold manually.`
        : `Decline ${buyer}'s ${money(offer.offer_amount_cents, offer.currency)} offer on ${where} for "${detail.listing.title}"?`,
      { confirmLabel: action === "accept" ? "Accept offer" : "Decline offer", cancelLabel: "Cancel" },
    );
    if (confirmed) offerActionMutation.mutate({ messageId: message.id, action });
  };
  const onOfferAction = (message: BuyerInboxMessage, action: "accept" | "decline" | "counter") => {
    if (action === "counter" && counterFor !== message.id) {
      setCounterFor(message.id);
      setCounterDollars(message.offer?.counter_min_cents != null ? (message.offer.counter_min_cents / 100).toFixed(2) : "");
      setActionError(null);
      return;
    }
    void askOfferAction(message, action);
  };
  const actionsByMessage = useMemo(() => {
    const byMessage = new Map<string, BuyerInboxOfferAction[]>();
    for (const action of detail.offer_actions ?? []) {
      const rows = byMessage.get(action.message_id) ?? [];
      rows.push(action);
      byMessage.set(action.message_id, rows);
    }
    return byMessage;
  }, [detail.offer_actions]);
  const decisionsByMessage = useMemo(
    () => new Map((detail.offer_decisions ?? []).map((decision) => [decision.message_id, decision])),
    [detail.offer_decisions],
  );
  const sendReply = async () => {
    const body = reply.trim();
    if (!body) return;
    const confirmed = await confirmDialog(
      `Send this reply to ${thread.buyer || "the buyer"} on ${marketplaceName(thread.marketplace)}?\n\n${body}`,
      { confirmLabel: "Send reply", cancelLabel: "Cancel" },
    );
    if (confirmed) replyMutation.mutate(body);
  };
  const sortedMessages = useMemo(
    () => [...detail.messages].sort((a, b) => a.created_at.localeCompare(b.created_at)),
    [detail.messages],
  );
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold">{thread.buyer || "Buyer"}</h2>
            <Badge variant="secondary" size="sm">{marketplaceName(thread.marketplace)}</Badge>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">{detail.listing.title}</p>
        </div>
        {detail.listing.conversation_id && onOpenListing ? (
          <Button type="button" variant="outline" size="sm" onClick={() => onOpenListing?.(detail.listing.conversation_id!)}>
            Open item
          </Button>
        ) : null}
      </div>

      <div className="flex flex-col gap-2">
        {sortedMessages.map((message) => (
          <div
            key={message.id}
            className={`max-w-[92%] rounded-xl border px-3 py-2 text-sm ${
              message.direction === "seller"
                ? "self-end border-primary/30 bg-primary/10"
                : "self-start border-border/60 bg-card/60"
            }`}
          >
            <div className="mb-1 flex flex-wrap items-center gap-2 text-2xs text-muted-foreground">
              <span>{message.direction === "seller" ? "You" : thread.buyer || "Buyer"}</span>
              <span>{when(message.created_at)}</span>
              {message.unread ? <Badge variant="secondary" size="sm">Unread</Badge> : null}
            </div>
            {message.body ? <p className="whitespace-pre-wrap break-words">{message.body}</p> : null}
            {message.offer ? (
              <OfferCard
                offer={message.offer}
                marketplace={thread.marketplace}
                actions={actionsByMessage.get(message.id) ?? []}
                decision={decisionsByMessage.get(message.id) ?? null}
                counterOpen={counterFor === message.id}
                counterDollars={counterDollars}
                disabled={offerActionMutation.isPending}
                onCounterDollars={setCounterDollars}
                onAction={(action) => onOfferAction(message, action)}
                onCounterCancel={() => { setCounterFor(null); setCounterDollars(""); setActionError(null); }}
              />
            ) : null}
          </div>
        ))}
        {detail.messages.length === 0 ? <PageNote>No messages in this conversation yet.</PageNote> : null}
      </div>

      {actionError ? <p role="alert" className="text-xs text-destructive">{actionError}</p> : null}
      {actionNotice ? <p role="status" className="text-xs text-muted-foreground">{actionNotice}</p> : null}

      {detail.replies.filter((row) => row.status !== "sent").map((row) => (
        <div key={row.id} className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs">
          <span className="font-medium">{row.status === "unconfirmed" ? "Unconfirmed reply" : row.status === "failed" ? "Reply not sent" : "Reply sending"}:</span>{" "}
          {row.status === "unconfirmed"
            ? "Check the marketplace before sending again."
            : row.status === "failed"
              ? row.error_class === "signed_out" ? "Reconnect the marketplace and try again." : "The marketplace refused it."
              : "Waiting for the marketplace."}
        </div>
      ))}

      <Panel divided={false} className="p-3">
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm font-medium">Reply</span>
            <Button type="button" variant="outline" size="sm" onClick={() => draftMutation.mutate()} disabled={draftMutation.isPending || replyMutation.isPending}>
              <SparklesIcon className="size-3.5" />
              {draftMutation.isPending ? "Drafting…" : "Draft with AI"}
            </Button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {QUICK_REPLIES.map((quick) => (
              <button
                key={quick}
                type="button"
                className="rounded-full border border-border/70 px-2.5 py-1 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                onClick={() => setReply(quick)}
                disabled={replyMutation.isPending}
              >
                {quick}
              </button>
            ))}
          </div>
          <Textarea
            value={reply}
            onChange={(event) => setReply(event.target.value)}
            placeholder="Write a reply to the buyer…"
            aria-label="Reply to buyer"
            rows={3}
            maxLength={4000}
            disabled={replyMutation.isPending}
          />
          {error ? <p role="alert" className="text-xs text-destructive">{error}</p> : null}
          {notice ? <p role="status" className="text-xs text-muted-foreground">{notice}</p> : null}
          <div className="flex items-center justify-between gap-2">
            <span className="text-2xs text-muted-foreground">You'll confirm before anything is sent. Replies are never retried automatically.</span>
            <Button type="button" size="sm" onClick={() => { void sendReply(); }} disabled={!reply.trim() || replyMutation.isPending}>
              <SendIcon className="size-3.5" />
              {replyMutation.isPending ? "Sending…" : "Send reply"}
            </Button>
          </div>
        </div>
      </Panel>
    </div>
  );
}

export function BuyerInboxPage({
  onOpenListing, onOpenConnections,
}: {
  onOpenListing?: (id: string) => void;
  onOpenConnections?: (targetId?: string) => void;
}) {
  const client = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [approvalNotice, setApprovalNotice] = useState<string | null>(null);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [rulesNotice, setRulesNotice] = useState<string | null>(null);
  const [rulesError, setRulesError] = useState<string | null>(null);
  const list = useQuery({
    queryKey: INBOX_KEY,
    queryFn: ({ signal }) => api.buyerInbox.list(signal),
    refetchInterval: POLL_MS,
  });
  const threads = useMemo(() => list.data?.threads ?? [], [list.data?.threads]);
  const activeId = selectedId ?? threads[0]?.id ?? null;
  const detail = useQuery({
    queryKey: [...INBOX_KEY, "thread", activeId],
    queryFn: ({ signal }) => api.buyerInbox.thread(activeId!, signal),
    enabled: Boolean(activeId),
  });
  const rulesQuery = useQuery({
    queryKey: [...INBOX_KEY, "offer-rules"],
    queryFn: ({ signal }) => api.buyerInbox.offerRules(signal),
  });
  const approvalsQuery = useQuery({
    queryKey: [...INBOX_KEY, "offer-approvals"],
    queryFn: ({ signal }) => api.buyerInbox.offerApprovals(signal),
    refetchInterval: POLL_MS,
  });
  const saveRule = useMutation({
    mutationFn: ({ marketplace, body }: { marketplace: string; body: BuyerOfferRuleInput }) =>
      api.buyerInbox.saveOfferRule(marketplace, body),
    onMutate: () => { setRulesError(null); setRulesNotice(null); },
    onSuccess: async (saved) => {
      setRulesNotice(saved.enabled
        ? `${marketplaceName(saved.marketplace)} offer rule is on. Every match still waits for your approval.`
        : `${marketplaceName(saved.marketplace)} offer rule saved paused.`);
      await client.invalidateQueries({ queryKey: INBOX_KEY });
    },
    onError: (failure) => setRulesError(failure instanceof Error ? failure.message : "Couldn't save this offer rule."),
  });
  const executeApproval = useMutation({
    mutationFn: (approval: BuyerOfferApproval) =>
      api.buyerInbox.executeOfferApproval(approval.id, { client_request_id: newRequestId(), confirm: true }),
    onMutate: () => { setApprovalError(null); setApprovalNotice(null); },
    onSuccess: async (result) => {
      const action = result.action;
      if (action?.status === "sent") {
        setApprovalNotice(action.action === "counter"
          ? `Counter sent on ${marketplaceName(result.approval.marketplace)}.`
          : `Offer ${action.action === "accept" ? "accepted" : "declined"} on ${marketplaceName(result.approval.marketplace)}.`);
      } else if (action?.status === "unconfirmed") {
        setApprovalNotice("The marketplace didn't confirm this offer action. Check the marketplace before acting again.");
      } else if (action?.status === "failed") {
        setApprovalError(offerActionFailure(action.error_class));
      } else if (result.approval.status === "approved") {
        setApprovalNotice("This offer approval was already confirmed.");
      } else {
        setApprovalNotice("Offer action is still being sent.");
      }
      await client.invalidateQueries({ queryKey: INBOX_KEY });
    },
    onError: (failure) => {
      setApprovalError(failure instanceof Error ? failure.message : "Couldn't execute this offer approval.");
      setApprovalNotice("The action may have been sent. Check the marketplace before acting again.");
    },
  });
  const dismissApproval = useMutation({
    mutationFn: (approval: BuyerOfferApproval) => api.buyerInbox.dismissOfferApproval(approval.id),
    onMutate: () => { setApprovalError(null); setApprovalNotice(null); },
    onSuccess: async () => {
      setApprovalNotice("Offer approval dismissed.");
      await client.invalidateQueries({ queryKey: INBOX_KEY });
    },
    onError: (failure) => setApprovalError(failure instanceof Error ? failure.message : "Couldn't dismiss this offer approval."),
  });
  const askApproval = async (approval: BuyerOfferApproval) => {
    const confirmed = await confirmDialog(approvalConfirmation(approval), {
      confirmLabel: approvalActionLabel(approval), cancelLabel: "Cancel",
    });
    if (confirmed) executeApproval.mutate(approval);
  };
  const markRead = useMutation({
    mutationFn: (threadId: string) => api.buyerInbox.markRead(threadId),
    onSuccess: (updated, threadId) => {
      client.setQueryData([...INBOX_KEY, "thread", threadId], updated);
      void client.invalidateQueries({ queryKey: INBOX_KEY });
    },
  });
  const markReadThread = markRead.mutate;
  const sync = useMutation({
    mutationFn: async () => {
      const results = await api.buyerInbox.sync();
      return results;
    },
    onSuccess: async () => {
      setSyncError(null);
      await client.invalidateQueries({ queryKey: INBOX_KEY });
    },
    onError: (failure) => setSyncError(failure instanceof Error ? failure.message : "Couldn't refresh the buyer inbox."),
  });
  const runSync = sync.mutate;
  const sources = useMemo(() => list.data?.sources ?? [], [list.data?.sources]);
  const unreadCount = detail.data?.thread.unread_count ?? 0;
  useEffect(() => {
    if (!activeId || unreadCount <= 0) return;
    markReadThread(activeId);
  }, [activeId, unreadCount, markReadThread]);
  useEffect(() => {
    let cancelled = false;
    const refresh = () => { if (!cancelled && document.visibilityState !== "hidden") runSync(); };
    refresh();
    const timer = window.setInterval(refresh, POLL_MS);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [runSync]);
  const groups = useMemo(() => {
    const byItem = new Map<string, { key: string; title: string; conversationId: string | null; threads: BuyerInboxThreadSummary[]; unread: number }>();
    for (const thread of threads) {
      const key = thread.conversation_id || `${thread.marketplace}:${thread.listing_id || thread.listing_title || thread.id}`;
      const existing = byItem.get(key);
      const group = existing || {
        key, title: thread.listing_title || "Untitled listing", conversationId: thread.conversation_id || null,
        threads: [], unread: 0,
      };
      group.threads.push(thread);
      group.unread += thread.unread_count ?? 0;
      if (!group.title || group.title === "Untitled listing") group.title = thread.listing_title || group.title;
      byItem.set(key, group);
    }
    return [...byItem.values()];
  }, [threads]);

  return (
    <WorkspacePage width="expanded">
      <PageHeader
        description="Buyer messages and incoming offers from your connected marketplaces, grouped by item."
        actions={
          <Button type="button" variant="outline" size="sm" onClick={() => sync.mutate()} disabled={sync.isPending}>
            <RefreshCwIcon className={sync.isPending ? "size-3.5 animate-spin" : "size-3.5"} />
            {sync.isPending ? "Refreshing…" : "Refresh"}
          </Button>
        }
      >
        <span className="sr-only">Buyer inbox</span>
      </PageHeader>
      {sources.filter((source) => source.state !== "connected").map((source) => (
        <div key={source.marketplace} role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-warning/40 bg-warning/10 px-3 py-2 text-xs">
          <span>{sourceLabel(source)}</span>
          {source.state === "signed_out" && onOpenConnections ? (
            <Button type="button" variant="outline" size="sm" onClick={() => onOpenConnections(source.marketplace)}>
              Reconnect {marketplaceName(source.marketplace)}
            </Button>
          ) : null}
        </div>
      ))}
      {syncError ? <PageNote role="alert" className="text-destructive">{syncError}</PageNote> : null}
      {approvalNotice ? <p role="status" className="text-xs text-muted-foreground">{approvalNotice}</p> : null}
      {approvalError ? <p role="alert" className="text-xs text-destructive">{approvalError}</p> : null}
      {approvalsQuery.data?.approvals.length ? (
        <Panel divided={false} className="p-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium">Offer approvals</span>
            <Badge variant="secondary" size="sm">{approvalsQuery.data.approvals.length} waiting</Badge>
          </div>
          <PageNote>Review each recommendation and confirm once before anything is sent. Nothing changes on the marketplace until you approve it.</PageNote>
          <div className="mt-3 grid gap-2">
            {approvalsQuery.data.approvals.map((approval) => (
              <div key={approval.id} className="flex flex-col gap-2 rounded-lg border border-border/60 bg-background/50 p-3 sm:flex-row sm:items-start sm:justify-between">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium">{approval.title || "Buyer offer"}</span>
                    <Badge variant="secondary" size="sm">{marketplaceName(approval.marketplace)}</Badge>
                  </div>
                  <p className="mt-1 text-xs text-foreground">
                    Offer {money(approval.offer_amount_cents, approval.currency)} ·{" "}
                    {approval.action === "counter"
                      ? `recommend counter at ${money(approval.counter_amount_cents, approval.currency)}`
                      : approval.action === "accept"
                        ? `recommend accept (floor ${money(approval.floor_cents, approval.currency)})`
                        : "recommend decline"}
                  </p>
                  {approval.detail || approval.reason ? (
                    <PageNote>{approval.detail || approval.reason}</PageNote>
                  ) : null}
                  {approval.linked_action?.status === "failed" && approval.linked_action.error_class ? (
                    <p role="alert" className="text-xs text-destructive">{offerActionFailure(approval.linked_action.error_class)}</p>
                  ) : null}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <Button
                    type="button" variant="ghost" size="sm"
                    onClick={() => setSelectedId(approval.thread_id)}
                  >
                    Open conversation
                  </Button>
                  <Button
                    type="button" size="sm"
                    onClick={() => { void askApproval(approval); }}
                    disabled={executeApproval.isPending || dismissApproval.isPending}
                  >
                    {approvalActionLabel(approval)}
                  </Button>
                  <Button
                    type="button" variant="outline" size="sm"
                    onClick={() => dismissApproval.mutate(approval)}
                    disabled={executeApproval.isPending || dismissApproval.isPending}
                  >
                    Dismiss
                  </Button>
                </div>
              </div>
            ))}
          </div>
        </Panel>
      ) : null}
      <Panel divided={false} className="p-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-medium">Offer rules</span>
          <Badge variant="secondary" size="sm">Paused by default</Badge>
        </div>
        <PageNote>Rules recommend Accept, Counter or Decline cards for incoming offers. Every recommendation waits for your confirmation; Anteroom never answers a buyer automatically.</PageNote>
        {rulesNotice ? <p role="status" className="mt-2 text-xs text-muted-foreground">{rulesNotice}</p> : null}
        {rulesError ? <p role="alert" className="mt-2 text-xs text-destructive">{rulesError}</p> : null}
        {rulesQuery.isError ? (
          <PageNote role="alert" className="mt-2 text-destructive">Couldn&apos;t load offer rules.</PageNote>
        ) : rulesQuery.isLoading ? (
          <PageNote className="mt-2">Loading offer rules…</PageNote>
        ) : (
          <div className="mt-3 grid gap-2 lg:grid-cols-2">
            {(rulesQuery.data?.rules ?? []).map((rule) => (
              <OfferRuleCard
                key={`${rule.marketplace}:${rule.updated_at ?? "unset"}`}
                rule={rule}
                busy={saveRule.isPending}
                onSave={(marketplace, body) => saveRule.mutate({ marketplace, body })}
              />
            ))}
          </div>
        )}
      </Panel>
      {list.isError ? (
        <PageError
          message={list.error instanceof Error ? list.error.message : "Couldn't load the buyer inbox."}
          action={<Button type="button" variant="outline" size="sm" onClick={() => { void list.refetch(); }}>Try again</Button>}
        />
      ) : list.isLoading ? (
        <PageNote>Loading buyer inbox…</PageNote>
      ) : threads.length === 0 ? (
        <EmptyRow>
          No buyer messages or offers yet. New messages and offers from connected marketplaces show up here.
        </EmptyRow>
      ) : (
        <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,360px)_minmax(0,1fr)]">
          <div className="flex min-w-0 flex-col gap-3">
            {groups.map((group) => (
              <Panel key={group.key} divided={false} className="p-2">
                <div className="flex items-start justify-between gap-2 px-1.5 pb-2 pt-1">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium" title={group.title}>{group.title}</p>
                    {group.unread > 0 ? <span className="mt-0.5 inline-block text-2xs text-primary">{group.unread} unread</span> : null}
                  </div>
                  {group.conversationId && onOpenListing ? (
                    <Button type="button" variant="ghost" size="sm" onClick={() => onOpenListing?.(group.conversationId!)}>
                      Open item
                    </Button>
                  ) : null}
                </div>
                <div className="flex flex-col gap-1">
                  {group.threads.map((thread) => {
                    const active = thread.id === activeId;
                    return (
                      <button
                        key={thread.id}
                        type="button"
                        onClick={() => setSelectedId(thread.id)}
                        aria-current={active ? "true" : undefined}
                        className={`flex w-full min-w-0 flex-col gap-0.5 rounded-lg border px-2.5 py-2 text-left transition-colors ${
                          active ? "border-primary/40 bg-primary/10" : "border-transparent hover:bg-accent"
                        }`}
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <span className="truncate text-sm font-medium">{thread.buyer || "Buyer"}</span>
                          <Badge variant="secondary" size="sm">{marketplaceName(thread.marketplace)}</Badge>
                          {(thread.unread_count ?? 0) > 0 ? (
                            <span className="ml-auto flex items-center gap-1 text-2xs text-primary">
                              <span className="size-1.5 rounded-full bg-primary" aria-hidden /> {thread.unread_count}
                            </span>
                          ) : null}
                        </span>
                        <span className="line-clamp-2 text-xs text-muted-foreground">{preview(thread.latest_message)}</span>
                        <span className="text-2xs text-muted-foreground">{when(thread.last_activity_at)}</span>
                      </button>
                    );
                  })}
                </div>
              </Panel>
            ))}
          </div>
          <Panel divided={false} className="min-w-0 p-4">
            {activeId && detail.isError ? (
              <PageError
                message={detail.error instanceof Error ? detail.error.message : "Couldn't load this conversation."}
                action={<Button type="button" variant="outline" size="sm" onClick={() => { void detail.refetch(); }}>Try again</Button>}
              />
            ) : activeId && detail.data ? (
              <ThreadDetailView
                detail={detail.data}
                onOpenListing={onOpenListing}
                onReplied={() => { void detail.refetch(); }}
              />
            ) : (
              <PageNote>Pick a conversation to read it and reply.</PageNote>
            )}
          </Panel>
        </div>
      )}
    </WorkspacePage>
  );
}
