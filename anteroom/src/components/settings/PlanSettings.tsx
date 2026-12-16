import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { SubscriptionPlanOption, SubscriptionSummary } from "../../api/types";
import { useWorkspaceRuntime } from "../../app/runtime";
import { cn } from "../../lib/utils";
import { PageError, PageSkeleton } from "../WorkspacePage";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Toggle, ToggleGroup } from "../ui/toggle-group";
import { SettingsNote, SettingsRow, SettingsSection } from "./SettingsLayout";

const currency = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

function formatPriceCents(cents: number): string {
  if (cents <= 0) return "$0";
  return currency.format(cents / 100);
}

function formatResetDate(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  }).format(parsed);
}

function UsageMeter({ used, limit, enforced }: { used: number; limit: number; enforced: boolean }) {
  const ratio = limit > 0 ? Math.min(1, used / limit) : 1;
  const pct = Math.round(ratio * 100);
  const exhausted = enforced && limit > 0 && used >= limit;
  const nearLimit = enforced && !exhausted && ratio >= 0.8;

  return (
    <div
      className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
      role="progressbar"
      aria-valuenow={used}
      aria-valuemin={0}
      aria-valuemax={limit}
    >
      <div
        className={cn(
          "h-full rounded-full transition-[width] duration-200",
          exhausted ? "bg-destructive" : nearLimit ? "bg-warning" : "bg-primary",
        )}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}

function PlanPriceLabel({ plan, interval }: { plan: SubscriptionPlanOption; interval: "monthly" | "annual" }) {
  if (plan.monthly_price_cents === 0) {
    return <span className="text-sm font-medium tabular-nums">Free</span>;
  }
  if (interval === "annual") {
    const monthlyEquivalent = Math.round(plan.annual_price_cents / 12);
    return (
      <div className="text-right">
        <div className="text-sm font-medium tabular-nums">{formatPriceCents(monthlyEquivalent)}/mo</div>
        <div className="text-xs text-muted-foreground tabular-nums">
          {formatPriceCents(plan.annual_price_cents)}/yr
        </div>
      </div>
    );
  }
  return <span className="text-sm font-medium tabular-nums">{formatPriceCents(plan.monthly_price_cents)}/mo</span>;
}

function formatPlanSummary(plan: SubscriptionPlanOption): string {
  const items =
    plan.monthly_listed_items === null
      ? "Unlimited items listed"
      : `${plan.monthly_listed_items.toLocaleString()} items listed/mo`;
  const credits =
    plan.monthly_credits === null
      ? "Unlimited Smart Credits"
      : plan.credits_one_time
        ? `${plan.monthly_credits.toLocaleString()} starter Smart Credits (one-time)`
        : `${plan.monthly_credits.toLocaleString()} Smart Credits/mo`;
  const extras: string[] = [];
  if (plan.features.growth_automations) {
    extras.push("Automations, Plaid & MCP");
  } else if (plan.features.core_sync) {
    extras.push("Auto-delist & Qty sync");
  }
  return [items, credits, ...extras].join(" · ");
}

function PlanBreakdown({ data }: { data: SubscriptionSummary }) {
  const {
    ai_listing,
    ai_listing_refund,
    photo_cutout,
    photo_studio,
    photo_refund,
    measurement_read,
    measurement_refund,
    comps_refresh,
    comps_refund,
  } = data.credits.breakdown;
  const parts: string[] = [];
  if (ai_listing.count > 0) {
    parts.push(`${ai_listing.count.toLocaleString()} AI listing${ai_listing.count === 1 ? "" : "s"} (${ai_listing.credits.toLocaleString()} cr)`);
  }
  if (photo_cutout.count > 0) {
    parts.push(`${photo_cutout.count.toLocaleString()} background cut${photo_cutout.count === 1 ? "" : "s"} (${photo_cutout.credits.toLocaleString()} cr)`);
  }
  if (photo_studio.count > 0) {
    parts.push(`${photo_studio.count.toLocaleString()} AI Studio edit${photo_studio.count === 1 ? "" : "s"} (${photo_studio.credits.toLocaleString()} cr)`);
  }
  if (measurement_read.count > 0) {
    parts.push(
      `${measurement_read.count.toLocaleString()} measurement read${measurement_read.count === 1 ? "" : "s"} (${measurement_read.credits.toLocaleString()} cr)`,
    );
  }
  if (comps_refresh.count > 0) {
    parts.push(
      `${comps_refresh.count.toLocaleString()} comps refresh${comps_refresh.count === 1 ? "" : "es"} (${comps_refresh.credits.toLocaleString()} cr)`,
    );
  }
  const refundCount = ai_listing_refund.count + photo_refund.count + measurement_refund.count + comps_refund.count;
  const refundCredits = ai_listing_refund.credits + photo_refund.credits + measurement_refund.credits + comps_refund.credits;
  if (refundCount > 0) {
    parts.push(`${refundCount.toLocaleString()} refunded (${refundCredits.toLocaleString()} cr)`);
  }
  if (parts.length === 0) {
    return (
      <SettingsNote>
        {data.credits.one_time ? "No starter Smart Credits spent yet." : "No Smart Credits spent yet this month."}
      </SettingsNote>
    );
  }
  return <SettingsNote>{parts.join(" · ")}</SettingsNote>;
}

function PlanTermsSection({ data, accountEmail }: { data: SubscriptionSummary; accountEmail?: string | null }) {
  const terms = data.billing_terms;
  if (!terms) {
    return (
      <SettingsSection id="subscription-terms" title="Plan terms">
        <SettingsRow
          title="Plan terms unavailable"
          description="This server didn’t send the plan terms. Update Anteroom on the server to see trial, renewal, and refund terms before paying for a plan."
        />
      </SettingsSection>
    );
  }

  const canCancel = !data.plan.unlimited && data.plan.monthly_price_cents > 0;
  const trialValue =
    terms.trial_days === 0 ? "No free trial" : `${terms.trial_days} ${terms.trial_days === 1 ? "day" : "days"}`;
  const renewalValue = terms.next_renewal_at ? formatResetDate(terms.next_renewal_at) : "Not scheduled";
  const body = accountEmail
    ? `Please cancel the paid Anteroom plan for ${accountEmail} and move me to the Free plan.`
    : "Please cancel my paid Anteroom plan and move me to the Free plan.";
  const cancelHref = `mailto:${terms.cancellation_support_email}?subject=${encodeURIComponent("Cancel my Anteroom plan")}&body=${encodeURIComponent(body)}`;

  return (
    <SettingsSection id="subscription-terms" title="Plan terms">
      <SettingsRow
        title="Price"
        description={
          terms.billing_enabled
            ? "The price for your current plan."
            : "Billing isn’t open yet. No payment method is on file and you won’t be charged for your plan."
        }
        inlineControl
        control={<strong className="text-sm font-medium tabular-nums">{terms.price_summary}</strong>}
      />
      <SettingsRow
        title="Trial"
        description={terms.trial_summary}
        inlineControl
        control={<span className="text-sm font-medium">{trialValue}</span>}
      />
      <SettingsRow
        title="Next renewal"
        description={terms.renewal_summary}
        inlineControl
        control={<span className="text-sm font-medium tabular-nums">{renewalValue}</span>}
      />
      <SettingsRow title="Refund terms" description={terms.refund_summary} />
      <SettingsRow
        title="Cancellation"
        description={terms.cancellation_summary}
        inlineControl
        control={
          canCancel ? (
            <Button size="sm" variant="outline" render={<a href={cancelHref} />}>
              Cancel plan
            </Button>
          ) : undefined
        }
      />
    </SettingsSection>
  );
}

export function PlanSettings() {
  const { account } = useWorkspaceRuntime();
  const [selectedInterval, setSelectedInterval] = useState<"monthly" | "annual" | null>(null);
  const subscription = useQuery({
    queryKey: ["subscription-plan", account?.id],
    queryFn: api.settings.subscription,
  });
  const data = subscription.data;
  const interval: "monthly" | "annual" =
    selectedInterval ?? (data?.plan.billing_interval === "annual" ? "annual" : "monthly");

  const limitsEnforced = data?.limits_enforced ?? false;
  const creditLimit = data?.credits.limit ?? null;
  const creditExhausted = creditLimit !== null && (data?.credits.used ?? 0) >= creditLimit;
  const creditNearLimit =
    limitsEnforced && !creditExhausted && creditLimit !== null && creditLimit > 0 && (data?.credits.used ?? 0) / creditLimit >= 0.8;

  const itemLimit = data?.listed_items.limit ?? null;
  const itemExhausted = itemLimit !== null && (data?.listed_items.used ?? 0) >= itemLimit;

  return (
    <>
      <SettingsSection
        id="subscription-plan"
        title="Plan & Smart Credits"
        headerAction={
          <Button
            variant="outline"
            size="sm"
            disabled={subscription.isFetching}
            onClick={() => void subscription.refetch()}
          >
            Refresh
          </Button>
        }
      >
        {subscription.isPending && <PageSkeleton label="Loading subscription plan" cards={2} />}
        {subscription.isError && <PageError message={`Couldn’t load your plan. ${subscription.error.message}`} />}
        {data && (
          <>
            <SettingsRow
              title={
                <>
                  <span>{data.plan.name}</span>
                  {data.plan.unlimited ? (
                    <Badge variant="secondary" size="sm">
                      Unlimited
                    </Badge>
                  ) : data.plan.billing_interval === "annual" && data.plan.annual_price_cents > 0 ? (
                    <Badge variant="outline" size="sm">
                      Annual
                    </Badge>
                  ) : null}
                </>
              }
              description={data.plan.tagline}
              inlineControl
              control={
                <strong className="text-lg font-semibold tabular-nums">
                  {data.plan.unlimited
                    ? "Unmetered"
                    : data.plan.monthly_price_cents === 0
                      ? "Free"
                      : data.plan.billing_interval === "annual" && data.plan.annual_price_cents > 0
                        ? `${formatPriceCents(data.plan.annual_price_cents)}/yr`
                        : `${formatPriceCents(data.plan.monthly_price_cents)}/mo`}
                </strong>
              }
            >
              {!data.plan.unlimited && !limitsEnforced && (
                <SettingsNote>
                  Usage is tracked for preview. Monthly Smart Credit and listing caps aren’t enforced yet, so your
                  listings and AI tools keep working until self-serve upgrades are available.
                </SettingsNote>
              )}
            </SettingsRow>

            <SettingsRow
              title="Smart Credits"
              description={
                data.credits.one_time
                  ? "One-time starter allowance"
                  : `Resets ${formatResetDate(data.resets_at)} (UTC)`
              }
              inlineControl
              control={
                <span
                  className={cn(
                    "text-sm font-medium tabular-nums",
                    limitsEnforced && creditExhausted
                      ? "text-destructive-foreground"
                      : creditNearLimit
                        ? "text-warning-foreground"
                        : "text-foreground",
                  )}
                >
                  {creditLimit === null
                    ? `${data.credits.used.toLocaleString()} used · Unlimited`
                    : `${data.credits.used.toLocaleString()} / ${creditLimit.toLocaleString()}`}
                </span>
              }
            >
              {creditLimit !== null && (
                <UsageMeter used={data.credits.used} limit={creditLimit} enforced={limitsEnforced} />
              )}
              <PlanBreakdown data={data} />
              {creditExhausted && limitsEnforced && (
                <SettingsNote tone="error">
                  {data.credits.one_time
                    ? "Starter Smart Credits are used up. Manual listing, editing, updates, and delisting still work."
                    : "Monthly Smart Credits are used up. Manual listing, editing, updates, and delisting still work."}
                </SettingsNote>
              )}
              {creditExhausted && !limitsEnforced && (
                <SettingsNote>
                  You’ve passed this plan’s {creditLimit.toLocaleString()}-credit{" "}
                  {data.credits.one_time ? "one-time starter" : "monthly"} allowance (
                  {data.credits.used.toLocaleString()} used). Caps aren’t enforced yet, so AI drafting and AI Studio
                  continue working.
                </SettingsNote>
              )}
            </SettingsRow>

            <SettingsRow
              title="Items listed this month"
              description={
                itemLimit === null
                  ? "Manual listing, imports, and bulk cross-listing never use Smart Credits."
                  : "Cross-listing the same item to additional marketplaces counts once. Relists don’t count."
              }
              inlineControl
              control={
                <span
                  className={cn(
                    "text-sm font-medium tabular-nums",
                    limitsEnforced && itemExhausted ? "text-destructive-foreground" : "text-foreground",
                  )}
                >
                  {itemLimit === null
                    ? `${data.listed_items.used.toLocaleString()} · Unlimited`
                    : `${data.listed_items.used.toLocaleString()} / ${itemLimit.toLocaleString()}`}
                </span>
              }
            >
              {itemLimit !== null && (
                <UsageMeter used={data.listed_items.used} limit={itemLimit} enforced={limitsEnforced} />
              )}
              {itemExhausted && limitsEnforced && (
                <SettingsNote tone="error">
                  You’ve reached this month’s {itemLimit}-item {data.plan.name} limit. Paid plans include unlimited listings.
                  Upgrade in Settings → Usage.
                </SettingsNote>
              )}
              {itemExhausted && !limitsEnforced && (
                <SettingsNote>
                  You’ve passed the {itemLimit}-item {data.plan.name} monthly threshold (
                  {data.listed_items.used.toLocaleString()} listed). Listing caps aren’t enforced yet, so manual, bulk,
                  and cross-listing continue working.
                </SettingsNote>
              )}
            </SettingsRow>

            <p className="px-3 py-3 text-xs text-muted-foreground sm:px-4">
              Smart Credit rates: AI listing {data.credit_weights.ai_listing} credits · Background removal{" "}
              {data.credit_weights.photo_cutout} credit · AI Studio edit {data.credit_weights.photo_studio} credits ·
              Measurement read {data.credit_weights.measurement_read} credits · Comps refresh{" "}
              {data.credit_weights.comps_refresh} credits · Manual &amp; bulk cross-listing 0 credits.
            </p>
          </>
        )}
      </SettingsSection>

      {data && <PlanTermsSection data={data} accountEmail={account?.email} />}

      {data && (
        <SettingsSection
          id="subscription-tiers"
          title="Available plans"
          headerAction={
            <ToggleGroup
              aria-label="Billing interval"
              value={[interval]}
              onValueChange={(values) => {
                const next = values[0];
                if (next === "monthly" || next === "annual") setSelectedInterval(next);
              }}
            >
              <Toggle value="monthly">Monthly</Toggle>
              <Toggle value="annual">Annual (2 mo free)</Toggle>
            </ToggleGroup>
          }
        >
          {data.plans.map((tier) => {
            const isCurrent = data.plan.id === tier.id;
            return (
              <SettingsRow
                key={tier.id}
                className={isCurrent ? "bg-accent/50" : undefined}
                title={
                  <>
                    <span>{tier.name}</span>
                    {isCurrent ? (
                      <Badge variant="default" size="sm">
                        Current
                      </Badge>
                    ) : tier.recommended ? (
                      <Badge variant="outline" size="sm">
                        Popular
                      </Badge>
                    ) : null}
                  </>
                }
                description={formatPlanSummary(tier)}
                inlineControl
                control={<PlanPriceLabel plan={tier} interval={interval} />}
              />
            );
          })}
          <p className="px-3 py-3 text-xs text-muted-foreground sm:px-4">
            Every paid plan includes unlimited manual and bulk cross-listing across all 5 marketplaces, native listing
            forms, auto-delist, and quantity sync. Pro and Business include sharing, auto-offers, auto-relist, Plaid
            P&amp;L, and MCP. Paid Smart Credits reset on the 1st of each UTC month.
            {!limitsEnforced
              ? " Self-serve plan upgrades aren’t open yet; plan limits stay off until upgrades are available."
              : ""}
          </p>
        </SettingsSection>
      )}
    </>
  );
}
