import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRightIcon, ChevronDownIcon, RefreshCwIcon } from "lucide-react";

import { api } from "../api/client";
import { IDLE_POLL_MS, pollMs } from "../api/polling";
import {
  autoRelistCadenceQuery,
  autoRelistRulesQuery,
  autoRelistScheduledQuery,
} from "../api/pageQueries";
import type {
  AutoRelistMarketplace,
  AutoRelistRule,
  AutoRelistRuleBody,
  RelistRefresh,
  RelistScheduleCadence,
  RelistScheduleCadenceBody,
} from "../api/automations";
import { optionsForField } from "../dropdownOptions";
import { SearchableMultiSelect } from "./ListingFormControls";
import { browserTimezone } from "./automationsFormat";
import {
  CadencePanel,
  cadenceWindowFromConfig,
  validateCadenceWindowForm,
  type CadenceWindowFormState,
} from "./CadencePanel";
import { formatRelistCadenceSummary, formatSlotWhen } from "./draftCadenceFormat";
import { Skeleton } from "./ui/skeleton";
import { confirmDialog } from "../ui/confirmDialog";
import { marketplaceName } from "./marketplaceNames";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from "./ui/collapsible";
import { Input } from "./ui/input";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";
import { EmptyRow, FormField, PageError, PageSection, Panel, ScrollableList } from "./WorkspacePage";

const KEY = autoRelistRulesQuery.queryKey;
const SCHEDULED_KEY = autoRelistScheduledQuery.queryKey;
const LOGS_KEY = ["auto-relist-logs"] as const;
const REFRESHES_KEY = ["auto-relist-refreshes"] as const;

const STATUS_LABELS = new Map([
  ["completed", "Relisted"],
  ["failed", "Relist failed"],
  ["down_needs_relist", "Old listing removed. Needs relisting."],
  ["relist_pending", "Relist in progress"],
  ["skipped_rule_disabled", "Skipped because Auto-Relist was off"],
  ["skipped_paused", "Skipped because Auto-Relist was paused"],
  ["dry_run", "Preview"],
]);

interface RuleFormState {
  minAgeDays: string;
  ebayGtcMinutes: string;
  dailyCap: string;
  priceMode: "none" | "percent" | "amount";
  priceValue: string;
  priceFloor: string;
  refreshEnabled: boolean;
  replaceLockedCopy: boolean;
  refreshCycles: string;
  regenerations: string;
  minLikes: string;
  maxLikes: string;
  minPrice: string;
  maxPrice: string;
  conditions: string[];
  keywords: string;
  labels: string[];
}

function formFromCadence(cadence: RelistScheduleCadence | undefined): CadenceWindowFormState {
  return cadenceWindowFromConfig(cadence, false);
}

function formFromRule(rule: AutoRelistRule): RuleFormState {
  return {
    minAgeDays: String(rule.min_age_days ?? 30),
    ebayGtcMinutes: String(rule.ebay_recreate_before_gtc_minutes ?? 30),
    dailyCap: String(rule.daily_cap ?? 25),
    priceMode: rule.price_adjust_mode ?? "none",
    priceValue: rule.price_adjust_value != null ? String(rule.price_adjust_value) : "",
    priceFloor: rule.price_floor != null ? String(rule.price_floor) : "",
    refreshEnabled: rule.refresh_enabled ?? false,
    replaceLockedCopy: rule.replace_locked_copy ?? true,
    refreshCycles: String(rule.max_refresh_cycles ?? 1),
    regenerations: String(rule.max_regenerations_per_day ?? 1),
    minLikes: rule.filters.min_likes != null ? String(rule.filters.min_likes) : "",
    maxLikes: rule.filters.max_likes != null ? String(rule.filters.max_likes) : "",
    minPrice: rule.filters.min_price != null ? String(rule.filters.min_price) : "",
    maxPrice: rule.filters.max_price != null ? String(rule.filters.max_price) : "",
    conditions: rule.filters.conditions ?? [],
    keywords: (rule.filters.keywords ?? []).join(", "),
    labels: rule.filters.labels ?? [],
  };
}

function splitCsv(text: string): string[] | undefined {
  const items = text.split(",").map((part) => part.trim()).filter(Boolean);
  return items.length ? items : undefined;
}

function bodyFromRuleForm(
  marketplace: AutoRelistMarketplace,
  form: RuleFormState,
  enabled: boolean,
  confirm: boolean,
): AutoRelistRuleBody {
  const filters: AutoRelistRuleBody["filters"] = {};
  if (form.minLikes.trim()) filters.min_likes = Number(form.minLikes);
  if (form.maxLikes.trim()) filters.max_likes = Number(form.maxLikes);
  if (form.minPrice.trim()) filters.min_price = Number(form.minPrice);
  if (form.maxPrice.trim()) filters.max_price = Number(form.maxPrice);
  if (form.conditions.length) filters.conditions = form.conditions;
  const keywords = splitCsv(form.keywords);
  if (keywords) filters.keywords = keywords;
  if (form.labels.length) filters.labels = form.labels;

  return {
    enabled,
    confirm,
    min_age_days: Number(form.minAgeDays) || 30,
    ebay_recreate_before_gtc_minutes: marketplace === "ebay" ? Number(form.ebayGtcMinutes) || 30 : null,
    daily_cap: Number(form.dailyCap) || 25,
    refresh_enabled: enabled && form.refreshEnabled,
    replace_locked_copy: form.replaceLockedCopy,
    max_refresh_cycles: form.refreshEnabled ? Number(form.refreshCycles) : 1,
    max_regenerations_per_day: form.refreshEnabled ? Number(form.regenerations) : 1,
    price_adjust_mode: form.priceMode === "none" ? null : form.priceMode,
    price_adjust_value: form.priceMode === "none" ? null : Number(form.priceValue) || null,
    price_floor: form.priceFloor.trim() ? Number(form.priceFloor) : null,
    filters,
  };
}

function ruleSummary(rule: AutoRelistRule, cadenceEnabled: boolean): string {
  const cadence = rule.marketplace === "ebay"
    ? `Recreates about ${rule.ebay_recreate_before_gtc_minutes ?? 30} min before eBay renews the listing`
    : `Listings at least ${rule.min_age_days} ${rule.min_age_days === 1 ? "day" : "days"} old`;
  const scheduled = cadenceEnabled && rule.marketplace !== "ebay" && (rule.scheduled_count ?? 0) > 0
    ? ` · ${rule.scheduled_count} scheduled`
    : "";
  const price = rule.price_adjust_mode && rule.price_adjust_value
    ? ` · Drop ${rule.price_adjust_mode === "percent" ? `${rule.price_adjust_value}%` : `$${rule.price_adjust_value}`}${rule.price_floor != null ? ` (floor $${rule.price_floor})` : ""}`
    : "";
  return `${cadence} · ${rule.relisted_today} of ${rule.daily_cap} relisted today${scheduled}${price}${rule.refresh_enabled ? " · Refresh at floor" : ""}`;
}

function refreshError(form: RuleFormState, enabled: boolean) {
  if (!enabled || form.priceMode === "none" || !(Number(form.priceValue) > 0) || !(Number(form.priceFloor) > 0)) {
    return "Turn on Auto-Relist and set a price drop and floor before enabling refresh.";
  }
  if (!form.refreshEnabled) return "";
  const cycles = Number(form.refreshCycles);
  if (!Number.isInteger(cycles) || cycles < 1 || cycles > 3) return "Choose 1 to 3 cycles per listing.";
  const limit = Number(form.regenerations);
  if (!Number.isInteger(limit) || limit < 1 || limit > Number(form.dailyCap)) {
    return "Enter at least 1 regeneration per day, up to the daily listing limit.";
  }
  return "";
}

const refreshLabels = new Map([
  ["queued", "Waiting to refresh"],
  ["preparing", "Preparing listing"],
  ["staged", "Ready to relist"],
  ["executing", "Relisting"],
  ["completed", "Relisted"],
  ["keep_at_floor", "Keeping the floor price"],
  ["review_needed", "Needs review"],
]);

const reviewReasons = new Map([
  ["cycle_cap_reached", "Cycle limit reached"],
  ["manual_pending", "Review pending edits"],
  ["locked_copy", "General text is locked"],
  ["locked_price", "General price is locked"],
  ["comps_below_threshold", "Comparable prices are too close to the floor"],
  ["preparation_stopped", "Preparation stopped"],
  ["listing_changed", "The listing changed during preparation"],
  ["comps_unavailable", "Comparable sales are unavailable"],
  ["rewrite_failed", "Could not rewrite the listing"],
  ["credit_limit", "Smart Credit limit reached"],
  ["validation_failed", "Check required marketplace fields"],
  ["replacement_failed", "Review the marketplace replacement"],
]);

function RefreshRow({ item, onOpenListing }: { item: RelistRefresh; onOpenListing?: (id: string) => void }) {
  const client = useQueryClient();
  const extra = useMutation({
    mutationFn: (action: "keep" | "extra") => action === "keep"
      ? api.automations.keepRelistingAtFloor(item.id) : api.automations.extraRelistCycle(item.id),
    onSettled: () => client.invalidateQueries({ queryKey: REFRESHES_KEY }),
  });
  const title = item.title || "Untitled listing";
  const marketplace = marketplaceName(item.marketplace);
  const reason = item.reason && (reviewReasons.get(item.reason) ?? item.reason.replace(/_/g, " "));
  const retry = ["comps_unavailable", "rewrite_failed", "credit_limit", "preparation_stopped", "validation_failed", "listing_changed"].includes(item.reason ?? "");
  const actionLabel = retry ? "Retry preparation" : "Run one more refresh";
  const confirmExtra = async () => {
    if (await confirmDialog(
      retry ? `Retry preparation for “${title}” on ${marketplace}? This can use Smart Credits.` :
      `Allow one more refresh for “${title}” on ${marketplace}? Auto-Relist can replace the listing and end open offers.`,
      { confirmLabel: actionLabel },
    )) extra.mutate("extra");
  };
  const confirmKeep = async () => {
    if (await confirmDialog(
      `Keep relisting “${title}” on ${marketplace} at the floor without regeneration? Relisting ends open offers.`,
      { confirmLabel: "Keep relisting at floor" },
    )) extra.mutate("keep");
  };
  return (
    <div className="flex flex-wrap items-center gap-3 px-4 py-3">
      <div className="min-w-0 flex-1 basis-48">
        <p className="truncate text-sm font-medium">{title}</p>
        <p role="status" className="text-xs text-muted-foreground tabular-nums">
          {marketplace} · {refreshLabels.get(item.status) ?? "Refresh status unavailable"} · {item.cycles} {item.cycles === 1 ? "cycle" : "cycles"}
          {reason ? ` · ${reason}` : ""}
        </p>
        {extra.error ? <PageError message={extra.error.message} /> : null}
      </div>
      {onOpenListing ? (
        <Button size="xs" variant="outline" onClick={() => onOpenListing(item.conversation_id)}>Open listing</Button>
      ) : null}
      {item.status === "review_needed" && ["cycle_cap_reached", "comps_below_threshold"].includes(item.reason ?? "") ? (
        <Button size="xs" variant="outline" disabled={extra.isPending} onClick={confirmKeep}>
          Keep relisting at floor
        </Button>
      ) : null}
      {item.status === "review_needed" && (retry || item.reason === "cycle_cap_reached") ? (
        <Button size="xs" variant="outline" disabled={extra.isPending} onClick={confirmExtra}>
          {extra.isPending ? <Spinner size="sm" /> : null}
          {actionLabel}
        </Button>
      ) : null}
    </div>
  );
}

export function AutoRelistSection({ onOpenListing }: { onOpenListing?: (id: string) => void } = {}) {
  const queryClient = useQueryClient();
  const timezone = browserTimezone();
  const rulesQuery = useQuery(autoRelistRulesQuery);
  const cadenceQuery = useQuery(autoRelistCadenceQuery(timezone));
  const scheduledQuery = useQuery(autoRelistScheduledQuery);
  const refreshes = useQuery({
    queryKey: REFRESHES_KEY,
    queryFn: ({ signal }) => api.automations.autoRelistRefreshes({ signal }),
    refetchInterval: (query) => pollMs(IDLE_POLL_MS, query),
  });
  const logsQuery = useQuery({
    queryKey: LOGS_KEY,
    queryFn: () => api.automations.autoRelistLogs(undefined, 30),
  });
  const [editing, setEditing] = useState<AutoRelistMarketplace | null>(null);
  const [editingCadence, setEditingCadence] = useState(false);
  const [preparationLimit, setPreparationLimit] = useState<string | null>(null);
  const [cadenceForm, setCadenceForm] = useState<CadenceWindowFormState>(() => formFromCadence(undefined));
  const { data: dropdowns } = useQuery({
    queryKey: ["catalog-dropdown-options"], queryFn: api.catalog.dropdownOptions,
    staleTime: Infinity, enabled: editing !== null,
  });
  const { data: conversations } = useQuery({
    queryKey: ["conversations"], queryFn: ({ signal }) => api.conversations.list({ signal }),
    enabled: editing !== null,
  });
  const conditionOptions = optionsForField(dropdowns?.forms, "general", "condition") ?? [];
  const labelOptions = useMemo(
    () => [...new Set(conversations?.flatMap((item) => item.vendoo_labels ?? []))].sort(),
    [conversations],
  );
  const [form, setForm] = useState<RuleFormState | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const cadence = cadenceQuery.data && typeof cadenceQuery.data.enabled === "boolean" ? cadenceQuery.data : undefined;
  const cadenceEnabled = Boolean(cadence?.enabled);
  const preparationCap = cadence?.preparation_daily_cap ?? 10;
  const cadenceUnavailable = cadenceQuery.isPending || cadenceQuery.isError || !cadence;
  const scheduled = Array.isArray(scheduledQuery.data) ? scheduledQuery.data : [];

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: KEY });
    void queryClient.invalidateQueries({ queryKey: SCHEDULED_KEY });
    void queryClient.invalidateQueries({ queryKey: ["auto-relist-cadence"] });
    void queryClient.invalidateQueries({ queryKey: LOGS_KEY });
    void queryClient.invalidateQueries({ queryKey: REFRESHES_KEY });
    void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    void queryClient.invalidateQueries({ queryKey: ["conversation"] });
    void queryClient.invalidateQueries({ queryKey: ["price-drop-preview"] });
  };

  const saveCadence = useMutation({
    mutationFn: (body: RelistScheduleCadenceBody) => api.automations.saveAutoRelistCadence(body),
    onSuccess: (res) => {
      const moved = res.reflowed_count ?? 0;
      if (preparationLimit !== null) {
        setNotice("Daily preparation limit saved.");
        setPreparationLimit(null);
      } else if (!res.enabled) {
        setNotice("Relist cadence turned off.");
      } else if (moved > 0) {
        setNotice(`Relist cadence saved · adjusted ${moved} scheduled ${moved === 1 ? "relist" : "relists"}.`);
      } else if (res.scheduled_count > 0) {
        setNotice(`Relist cadence saved · ${res.scheduled_count} ${res.scheduled_count === 1 ? "relist" : "relists"} scheduled.`);
      } else {
        setNotice("Relist cadence saved.");
      }
      setError("");
      setEditingCadence(false);
      refresh();
    },
    onError: (err: Error) => setError(err.message),
  });

  const skipScheduled = useMutation({
    mutationFn: (scheduleId: string) => api.automations.skipAutoRelistScheduled(scheduleId),
    onSuccess: (res) => {
      const moved = res.reflowed_count ?? 0;
      setNotice(
        moved > 0
          ? `Relist skipped for 24 hours · adjusted ${moved} queued ${moved === 1 ? "relist" : "relists"}.`
          : "Relist skipped for 24 hours.",
      );
      setError("");
      refresh();
    },
    onError: (err: Error) => setError(err.message),
  });

  const saveRule = useMutation({
    mutationFn: ({ marketplace, body }: { marketplace: AutoRelistMarketplace; body: AutoRelistRuleBody }) =>
      api.automations.saveAutoRelistRule(marketplace, body),
    onSuccess: (saved) => {
      setError("");
      const name = marketplaceName(saved.marketplace);
      setNotice(saved.enabled && saved.paused_reason
        ? `${name} Auto-Relist is set to resume when available.`
        : `${name} Auto-Relist ${saved.enabled ? "enabled" : "saved (off)"}.`);
      setEditing(null);
      setForm(null);
      refresh();
    },
    onError: (err: Error) => setError(err.message),
  });

  const runNow = useMutation({
    mutationFn: () => api.automations.runAutoRelist(),
    onSuccess: (res) => {
      setError("");
      setNotice(`Auto-relist pass finished: ${res.outcomes.length} listing ${res.outcomes.length === 1 ? "action" : "actions"} logged.`);
      refresh();
    },
    onError: (err: Error) => {
      setError(err.message);
      // Mobile Safari often drops long POSTs; the server may still have finished.
      refresh();
    },
  });

  const rules = rulesQuery.data ?? [];
  const logs = logsQuery.data ?? [];
  const anyEnabled = rules.some((r) => r.enabled);
  const anyCadenceRuleEnabled = rules.some((r) => r.enabled && r.marketplace !== "ebay");
  const busy = saveRule.isPending || runNow.isPending || saveCadence.isPending || skipScheduled.isPending;

  const openCadenceEditor = () => {
    setCadenceForm(formFromCadence(cadence));
    setError("");
    setEditingCadence(true);
  };

  const saveCadenceOptions = (nextEnabled: boolean) => {
    if (!cadence) return;
    setError("");
    saveCadence.mutate({
      enabled: nextEnabled,
      preparation_daily_cap: preparationLimit === null ? preparationCap : Number(preparationLimit),
      window_start: cadence.window_start,
      window_end: cadence.window_end,
      weekdays: cadence.weekdays.length ? cadence.weekdays : [0, 1, 2, 3, 4, 5, 6],
      timezone: preparationLimit !== null ? cadence.timezone : timezone,
      start_next_day: cadence.start_next_day,
    });
  };

  const handleSaveCadence = () => {
    const windowError = validateCadenceWindowForm(cadenceForm, "relist cadence");
    if (windowError) {
      setError(windowError);
      return;
    }
    setError("");
    saveCadence.mutate({
      enabled: true,
      preparation_daily_cap: preparationCap,
      window_start: cadenceForm.windowStart,
      window_end: cadenceForm.windowEnd,
      weekdays: cadenceForm.weekdays,
      timezone,
      start_next_day: cadenceForm.startNextDay,
    });
  };

  const toggleRule = async (rule: AutoRelistRule, nextEnabled: boolean) => {
    setError("");
    if (nextEnabled) {
      const gtcMinutes = rule.ebay_recreate_before_gtc_minutes ?? 30;
      const modeText = rule.marketplace === "ebay"
        ? `recreate eligible eBay listings about ${gtcMinutes} ${gtcMinutes === 1 ? "minute" : "minutes"} before eBay renews them`
        : `replace eligible ${marketplaceName(rule.marketplace)} listings at least ${rule.min_age_days} ${rule.min_age_days === 1 ? "day" : "days"} old`;
      const name = marketplaceName(rule.marketplace);
      const prompt = rule.paused_reason
        ? `Resume Auto-Relist for ${name} when available? Auto-Relist is paused. When it resumes, Anteroom will`
        : `Turn on Auto-Relist for ${name}? Anteroom will`;
      const ok = await confirmDialog(
        `${prompt} ${modeText}, up to ${rule.daily_cap} ${rule.daily_cap === 1 ? "listing" : "listings"} per day. Relisting ends any open offers on the old listing.`,
        { confirmLabel: rule.paused_reason ? "Resume when available" : "Enable auto-relist" },
      );
      if (!ok) return;
    }
    const body = bodyFromRuleForm(rule.marketplace, formFromRule(rule), nextEnabled, nextEnabled);
    saveRule.mutate({ marketplace: rule.marketplace, body });
  };

  const openEditor = (rule: AutoRelistRule) => {
    setError("");
    if (editing === rule.marketplace) {
      setEditing(null);
      setForm(null);
    } else {
      setEditing(rule.marketplace);
      setForm(formFromRule(rule));
    }
  };

  const saveEdited = async (rule: AutoRelistRule) => {
    if (!form) return;
    setError("");
    const body = bodyFromRuleForm(rule.marketplace, form, rule.enabled, rule.enabled);
    saveRule.mutate({ marketplace: rule.marketplace, body });
  };

  return (
    <PageSection
      aria-label="Auto-relist and eBay auto-recreate"
      title="Auto-relist and eBay auto-recreate"
      description="Auto-Relist starts off. Turn it on for each marketplace where you want Anteroom to replace older listings automatically. Relisting ends any open offers on the old listing."
      actions={anyEnabled ? (
        <Button size="xs" variant="outline" disabled={busy} onClick={() => runNow.mutate()}>
          {runNow.isPending ? <Spinner size="sm" /> : <RefreshCwIcon className="size-3.5" />}
          Run due relists
        </Button>
      ) : null}
    >
      {error ? <PageError message={error} /> : null}
      {notice ? <p role="status" className="text-xs text-muted-foreground">{notice}</p> : null}

      {cadenceQuery.isError ? (
        <div className="flex flex-wrap items-center gap-2">
          <PageError message="Could not load Relist cadence settings." />
          <Button size="xs" variant="outline" disabled={cadenceQuery.isFetching} onClick={() => void cadenceQuery.refetch()}>
            Retry
          </Button>
        </div>
      ) : null}

      <CadencePanel
        title="Relist cadence"
        summary={
          <>
            {cadence ? formatRelistCadenceSummary(cadence) : "Off · 9:00 AM–5:00 PM · Every day"}
            {cadenceEnabled
              ? cadence?.next_scheduled_at
                ? ` · Next relist: ${formatSlotWhen(cadence.next_scheduled_at)}`
                : " · Spreads each marketplace's daily cap across this window"
              : " · Spread Poshmark, Mercari, and Depop relists across the day"}
          </>
        }
        editing={editingCadence}
        busy={busy}
        saving={saveCadence.isPending}
        editDisabled={cadenceUnavailable || preparationLimit !== null}
        headerExtra={
          <Switch
            size="sm"
            checked={cadenceEnabled}
            disabled={busy || cadenceUnavailable || preparationLimit !== null}
            aria-label="Spread auto-relists across cadence"
            onCheckedChange={saveCadenceOptions}
          />
        }
        form={cadenceForm}
        timezone={timezone}
        windowStartAriaLabel="Relist cadence window start"
        windowEndAriaLabel="Relist cadence window end"
        startNextDayDescription="Fill tomorrow's slots first instead of remaining slots today. Saving adjusts scheduled relists automatically."
        startNextDayAriaLabel="Start relist cadence on next active day"
        footerNote={
          <p className="text-xs text-muted-foreground">
            Each enabled marketplace (Poshmark, Mercari, Depop) spreads its daily cap evenly across this window. eBay Auto-recreate still runs before each listing&apos;s 30-day renewal.
          </p>
        }
        onEdit={openCadenceEditor}
        onCancel={() => setEditingCadence(false)}
        onSave={handleSaveCadence}
        onChange={setCadenceForm}
      />

      {cadence ? (
        <Panel divided={false}>
          <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
            <div className="min-w-0 flex-1 basis-48">
              <p className="text-sm font-medium">Daily preparation limit</p>
              <p className="text-xs text-muted-foreground">
                Prepare up to {preparationCap} {preparationCap === 1 ? "refresh" : "refreshes"} per day across all marketplaces, even with cadence off.
              </p>
            </div>
            {preparationLimit === null ? (
              <Button size="xs" variant="outline" disabled={busy || editingCadence}
                onClick={() => setPreparationLimit(String(preparationCap))}>Edit limit</Button>
            ) : (
              <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
                event.preventDefault();
                saveCadenceOptions(cadenceEnabled);
              }}>
                <FormField label="Preparations per day">
                  <Input className="w-24" type="number" required min={1} max={2147483647} disabled={busy} value={preparationLimit}
                    onChange={(event) => setPreparationLimit(event.target.value)} />
                </FormField>
                <Button type="submit" size="xs" disabled={busy}>Save limit</Button>
                <Button type="button" size="xs" variant="ghost" disabled={busy}
                  onClick={() => setPreparationLimit(null)}>Cancel</Button>
              </form>
            )}
          </div>
        </Panel>
      ) : null}

      {rulesQuery.isError ? (
        <div className="flex flex-wrap items-center gap-2">
          <PageError message="Could not load Auto-Relist settings." />
          <Button size="xs" variant="outline" disabled={rulesQuery.isFetching} onClick={() => void rulesQuery.refetch()}>
            Retry
          </Button>
        </div>
      ) : null}
      <Panel>
        {rulesQuery.isPending ? (
          <div role="status" aria-label="Loading Auto-Relist settings" aria-busy="true" className="divide-y divide-border">
            {[0, 1, 2].map((row) => (
              <div key={row} className="flex items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0 space-y-2">
                  <Skeleton className="h-4 w-28" />
                  <Skeleton className="h-3 w-40 max-w-full" />
                </div>
                <Skeleton className="h-5 w-20 shrink-0" />
              </div>
            ))}
          </div>
        ) : null}
        {rules.map((rule) => {
          const isEditing = editing === rule.marketplace && form !== null;
          const issue = isEditing ? refreshError(form, rule.enabled) : "";
          return (
            <div key={rule.marketplace} className="px-4 py-3">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1 basis-48">
                  <p className="flex flex-wrap items-center gap-x-2 text-sm font-medium text-foreground">
                    {marketplaceName(rule.marketplace)}
                    {rule.marketplace === "ebay" ? " · Auto-recreate" : " · Auto-relist"}
                    {rule.paused_reason ? <Badge variant="warning">Paused</Badge> : null}
                  </p>
                  <p className="text-xs text-muted-foreground">{ruleSummary(rule, cadenceEnabled)}</p>
                  {rule.paused_reason ? (
                    <p id={`relist-${rule.marketplace}-pause`} className="mt-1 text-xs text-muted-foreground">{rule.paused_reason}</p>
                  ) : null}
                </div>
                <div className="flex items-center gap-3">
                  <Button size="xs" variant="ghost" disabled={busy} onClick={() => openEditor(rule)}>
                    {isEditing ? "Close" : "Configure"}
                  </Button>
                  <div className="flex items-center gap-2">
                    {rule.paused_reason ? <span className="text-xs text-muted-foreground">Resume when available</span> : null}
                    <Switch
                      size="sm"
                      checked={rule.enabled}
                      disabled={busy}
                      aria-label={rule.paused_reason
                        ? `Resume ${marketplaceName(rule.marketplace)} Auto-Relist when available`
                        : `Enable auto-relist for ${marketplaceName(rule.marketplace)}`}
                      aria-describedby={rule.paused_reason ? `relist-${rule.marketplace}-pause` : undefined}
                      onCheckedChange={(checked) => void toggleRule(rule, checked)}
                    />
                  </div>
                </div>
              </div>

              {isEditing ? (
                <div className="mt-3 space-y-3 rounded-lg border border-border/60 p-3 text-xs">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    {rule.marketplace === "ebay" ? (
                      <FormField label="Minutes before eBay renews the listing">
                        <Input
                          type="number"
                          min={5}
                          max={1440}
                          value={form.ebayGtcMinutes}
                          onChange={(e) => setForm({ ...form, ebayGtcMinutes: e.target.value })}
                        />
                      </FormField>
                    ) : (
                      <FormField label="Minimum age (days, min 30)">
                        <Input
                          type="number"
                          min={30}
                          max={365}
                          value={form.minAgeDays}
                          onChange={(e) => setForm({ ...form, minAgeDays: e.target.value })}
                        />
                      </FormField>
                    )}
                    <FormField label="Listings per day (1–100)">
                      <Input
                        type="number"
                        min={1}
                        max={100}
                        value={form.dailyCap}
                        onChange={(e) => setForm({ ...form, dailyCap: e.target.value })}
                      />
                    </FormField>
                    <FormField label="Price adjustment">
                      <Select
                        value={form.priceMode}
                        onValueChange={(next) => setForm({ ...form, priceMode: (next || "none") as RuleFormState["priceMode"] })}
                      >
                        <SelectTrigger size="sm" aria-label="Price adjustment mode">
                          <SelectValue>
                            {form.priceMode === "percent" ? "Drop by %" : form.priceMode === "amount" ? "Drop by $" : "Keep same price"}
                          </SelectValue>
                        </SelectTrigger>
                        <SelectPopup>
                          <SelectItem value="none">Keep same price</SelectItem>
                          <SelectItem value="percent">Drop by %</SelectItem>
                          <SelectItem value="amount">Drop by $</SelectItem>
                        </SelectPopup>
                      </Select>
                    </FormField>
                  </div>

                  {form.priceMode !== "none" ? (
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <FormField label={form.priceMode === "percent" ? "Drop percent (%)" : "Drop amount ($)"}>
                        <Input
                          type="number"
                          min="0.01"
                          step="0.01"
                          value={form.priceValue}
                          onChange={(e) => setForm({ ...form, priceValue: e.target.value })}
                        />
                      </FormField>
                      <FormField label={form.refreshEnabled ? "Price floor ($)" : "Price floor ($, optional)"}>
                        <Input
                          type="number"
                          min="0"
                          step="0.01"
                          placeholder="No floor"
                          value={form.priceFloor}
                          onChange={(e) => setForm({ ...form, priceFloor: e.target.value })}
                        />
                      </FormField>
                    </div>
                  ) : null}

                  <div className="space-y-2 border-y border-border/50 py-3">
                    <label className="flex items-center justify-between gap-3 font-medium">
                      Regenerate before relisting
                      <Switch size="sm" aria-label="Regenerate before relisting" checked={form.refreshEnabled}
                        disabled={busy || (!form.refreshEnabled && !!issue)}
                        onCheckedChange={(refreshEnabled) => setForm({ ...form, refreshEnabled })} />
                    </label>
                    <p className="text-muted-foreground">
                      At the price floor, refresh the General title, description and tags. Locked facts and marketplace fields stay locked.
                    </p>
                    {form.refreshEnabled ? (
                      <>
                        <label className="flex items-center justify-between gap-3">
                          Replace locked General title, description and tags
                          <Switch size="sm" aria-label="Replace locked General title, description and tags"
                            checked={form.replaceLockedCopy} disabled={busy}
                            onCheckedChange={(replaceLockedCopy) => setForm({ ...form, replaceLockedCopy })} />
                        </label>
                        <div className="grid gap-3 sm:grid-cols-2">
                          <FormField label="Cycles per listing (1–3)">
                            <Input type="number" min={1} max={3} value={form.refreshCycles}
                              onChange={(e) => setForm({ ...form, refreshCycles: e.target.value })} />
                          </FormField>
                          <FormField label="Regenerations per day">
                            <Input type="number" min={1} max={form.dailyCap} value={form.regenerations}
                              onChange={(e) => setForm({ ...form, regenerations: e.target.value })} />
                          </FormField>
                        </div>
                      </>
                    ) : null}
                    {issue ? <p role="status" className={form.refreshEnabled ? "text-destructive-foreground" : "text-muted-foreground"}>{issue}</p> : null}
                  </div>

                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <FormField label="Min likes / watchers">
                      <Input type="number" min={0} placeholder="Any" value={form.minLikes}
                        onChange={(e) => setForm({ ...form, minLikes: e.target.value })} />
                    </FormField>
                    <FormField label="Max likes / watchers">
                      <Input type="number" min={0} placeholder="Any" value={form.maxLikes}
                        onChange={(e) => setForm({ ...form, maxLikes: e.target.value })} />
                    </FormField>
                    <FormField label="Min price ($)">
                      <Input type="number" min={0} step="0.01" placeholder="Any" value={form.minPrice}
                        onChange={(e) => setForm({ ...form, minPrice: e.target.value })} />
                    </FormField>
                    <FormField label="Max price ($)">
                      <Input type="number" min={0} step="0.01" placeholder="Any" value={form.maxPrice}
                        onChange={(e) => setForm({ ...form, maxPrice: e.target.value })} />
                    </FormField>
                  </div>

                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <FormField label="Conditions" htmlFor={`relist-${rule.marketplace}-conditions`}>
                      <SearchableMultiSelect
                        id={`relist-${rule.marketplace}-conditions`}
                        fieldKey="conditions"
                        value={form.conditions}
                        options={[...new Set([...conditionOptions, ...form.conditions])]}
                        onChange={(conditions) => setForm({ ...form, conditions })}
                        disabled={busy}
                      />
                    </FormField>
                    <FormField label="Keywords (comma-separated)">
                      <Input placeholder="vintage, denim" value={form.keywords}
                        onChange={(e) => setForm({ ...form, keywords: e.target.value })} />
                    </FormField>
                    <FormField label="Labels" htmlFor={`relist-${rule.marketplace}-labels`}>
                      <SearchableMultiSelect
                        id={`relist-${rule.marketplace}-labels`}
                        fieldKey="labels"
                        value={form.labels}
                        options={[...new Set([...labelOptions, ...form.labels])]}
                        onChange={(labels) => setForm({ ...form, labels })}
                        disabled={busy}
                        selectionOnly={false}
                      />
                    </FormField>
                  </div>

                  <div className="flex gap-2">
                    <Button size="xs" disabled={busy || (form.refreshEnabled && !!issue)} onClick={() => void saveEdited(rule)}>
                      {saveRule.isPending ? <Spinner size="sm" /> : null}
                      Save settings
                    </Button>
                    <Button size="xs" variant="ghost" disabled={busy} onClick={() => { setEditing(null); setForm(null); }}>
                      Cancel
                    </Button>
                  </div>
                </div>
              ) : null}
            </div>
          );
        })}
      </Panel>

      {refreshes.isError ? <PageError message="Could not load listing refreshes." /> : null}
      {refreshes.data?.length ? (
        <Panel>
          <h3 className="px-4 py-2.5 text-xs font-medium text-muted-foreground">Listing refreshes</h3>
          <ScrollableList label="Listing refreshes" className="divide-y divide-border/50">
            {refreshes.data.map((item) => (
              <RefreshRow key={item.id} item={item} onOpenListing={onOpenListing} />
            ))}
          </ScrollableList>
        </Panel>
      ) : null}

      {scheduled.length ? (
        <Panel divided={false}>
          <div className="flex items-center justify-between gap-2 border-b border-border/50 px-4 py-2.5 text-xs font-medium text-muted-foreground">
            <span>Scheduled relists ({scheduled.length})</span>
          </div>
          <ScrollableList label="Scheduled relists">
            <ul className="divide-y divide-border/50">
              {scheduled.map((item) => (
                <li key={item.id} className="flex flex-col gap-2 px-4 py-2.5 text-sm sm:flex-row sm:items-center sm:gap-x-4">
                  <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span className="truncate font-medium text-foreground">{item.title || item.conversation_id}</span>
                    <span className="text-xs text-muted-foreground tabular-nums sm:truncate">
                      Cadence · Scheduled for {formatSlotWhen(item.scheduled_for)} on {marketplaceName(item.marketplace)}
                      {item.price != null && item.proposed_price != null && item.price !== item.proposed_price
                        ? ` · $${item.price} → $${item.proposed_price}`
                        : ""}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    {onOpenListing ? (
                      <Button type="button" size="xs" variant="outline" onClick={() => onOpenListing(item.conversation_id)}>
                        Open listing
                        <ArrowRightIcon />
                      </Button>
                    ) : null}
                    <Button
                      type="button"
                      size="xs"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => skipScheduled.mutate(item.id)}
                    >
                      Skip
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          </ScrollableList>
        </Panel>
      ) : cadenceEnabled && anyCadenceRuleEnabled ? (
        <EmptyRow>
          No eligible listings queued for relist yet. Older listings will be scheduled into the next open cadence slots automatically.
        </EmptyRow>
      ) : null}

      {logs.length ? (
        <Collapsible>
          <CollapsibleTrigger className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground">
            <ChevronDownIcon className="size-3.5" />
            Auto-relist log ({logs.length})
          </CollapsibleTrigger>
          <CollapsiblePanel className="mt-2">
            <Panel>
              <ScrollableList label="Auto-relist log" className="divide-y divide-border/50">
                {logs.map((entry) => (
                  <div key={entry.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-xs">
                    <div className="min-w-0">
                      <p className="truncate font-medium text-foreground">
                        {entry.title || entry.conversation_id} · {marketplaceName(entry.marketplace)}
                      </p>
                      <p className={entry.status === "failed" || entry.status === "down_needs_relist" ? "text-destructive-foreground" : "text-muted-foreground"}>
                        {STATUS_LABELS.get(entry.status) ?? "Unknown status"}
                        {entry.old_price != null && entry.new_price != null && entry.old_price !== entry.new_price
                          ? ` · $${entry.old_price} → $${entry.new_price}`
                          : ""}
                        {entry.reason ? ` · ${entry.reason}` : ""}
                      </p>
                    </div>
                    <span className="tabular-nums text-muted-foreground">
                      {entry.created_at ? new Date(entry.created_at).toLocaleString() : ""}
                    </span>
                  </div>
                ))}
              </ScrollableList>
            </Panel>
          </CollapsiblePanel>
        </Collapsible>
      ) : null}
    </PageSection>
  );
}
