/**
 * Scheduled Draft Publishing section on AutomationsPage.
 *
 * Seller opt-in only: drafts must be marked "Ready to list" and explicitly
 * scheduled for named marketplaces, either pinned to a specific date/time or
 * queued into the seller's automatic daily publishing cadence.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRightIcon, CalendarClockIcon, ChevronDownIcon } from "lucide-react";

import { api } from "../api/client";
import { refreshInventory } from "../api/inventoryRefresh";
import { scheduledDraftCadenceQuery, scheduledDraftsQuery } from "../api/pageQueries";
import type { DraftScheduleCadence, DraftScheduleCadenceBody, DraftScheduleMode, DraftScheduleState } from "../api/automations";
import { confirmDialog } from "../ui/confirmDialog";
import { browserTimezone, WEEKDAY_LABELS } from "./automationsFormat";
import { formatCadenceSummary, formatSlotWhen } from "./draftCadenceFormat";
import { marketplaceName } from "./marketplaceNames";
import { Button } from "./ui/button";
import { Checkbox } from "./ui/checkbox";
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from "./ui/collapsible";
import { Input } from "./ui/input";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";
import { Toggle, ToggleGroup } from "./ui/toggle-group";
import { EmptyRow, FormField, PageError, PageSection, Panel } from "./WorkspacePage";

const SCHEDULE_MARKETPLACES = ["ebay", "etsy", "poshmark", "mercari", "depop"] as const;
const KEY = scheduledDraftsQuery.queryKey;
const LOGS_KEY = ["scheduled-draft-logs"] as const;

interface CadenceFormState {
  dailyLimit: string;
  windowStart: string;
  windowEnd: string;
  weekdays: number[];
  startNextDay: boolean;
}

const HISTORY_STATUS_LABELS: Record<string, string> = {
  published: "Published",
  succeeded: "Published",
  completed: "Published",
  failed: "Failed",
  partial: "Partially published",
  needs_review: "Needs review",
  scheduled: "Scheduled",
  running: "Publishing",
  cancelled: "Cancelled",
  canceled: "Cancelled",
  skipped: "Skipped",
};

function historyStatusLabel(status: string): string {
  const key = status.toLowerCase();
  if (HISTORY_STATUS_LABELS[key]) return HISTORY_STATUS_LABELS[key];
  const words = key.replace(/_/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : status;
}

function defaultFutureInput(): string {
  const next = new Date(Date.now() + 60 * 60_000);
  next.setSeconds(0, 0);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${next.getFullYear()}-${pad(next.getMonth() + 1)}-${pad(next.getDate())}T${pad(next.getHours())}:${pad(next.getMinutes())}`;
}

function formFromCadence(cadence: DraftScheduleCadence | undefined): CadenceFormState {
  return {
    dailyLimit: String(cadence?.daily_limit ?? 5),
    windowStart: cadence?.window_start ?? "09:00",
    windowEnd: cadence?.window_end ?? "17:00",
    weekdays: cadence?.weekdays?.length ? [...cadence.weekdays] : [0, 1, 2, 3, 4, 5, 6],
    startNextDay: cadence?.start_next_day ?? true,
  };
}

function formatWhen(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : "Not scheduled";
}

function isFailedStatus(status: string | null | undefined): boolean {
  return status === "failed" || status === "needs_review";
}

function statusSummary(draft: DraftScheduleState): string {
  if (isFailedStatus(draft.scheduled_status)) {
    return `Failed: ${draft.scheduled_error || "Marketplace did not confirm publish."}`;
  }
  if (draft.scheduled_publish_at && draft.scheduled_marketplaces.length) {
    const prefix = draft.scheduled_mode === "cadence" ? "Cadence · " : "";
    return `${prefix}Scheduled for ${formatWhen(draft.scheduled_publish_at)} on ${draft.scheduled_marketplaces.map(marketplaceName).join(", ")}`;
  }
  if (draft.ready_to_list) {
    return "Ready to list · not scheduled yet";
  }
  return "Draft";
}

export function ScheduledDraftsSection({ onOpenListing }: { onOpenListing: (id: string) => void }) {
  const queryClient = useQueryClient();
  const timezone = browserTimezone();
  const draftsQuery = useQuery(scheduledDraftsQuery);
  const cadenceQuery = useQuery(scheduledDraftCadenceQuery(timezone));
  const logsQuery = useQuery({
    queryKey: LOGS_KEY,
    queryFn: () => api.automations.scheduledDraftLogs(30),
  });
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [modeOverride, setModeOverride] = useState<DraftScheduleMode | null>(null);
  const [whenInput, setWhenInput] = useState(defaultFutureInput);
  const [markets, setMarkets] = useState<string[]>(["poshmark"]);
  const [editingCadence, setEditingCadence] = useState(false);
  const [cadenceForm, setCadenceForm] = useState<CadenceFormState>(() => formFromCadence(undefined));
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const cadence = cadenceQuery.data && typeof cadenceQuery.data.daily_limit === "number" ? cadenceQuery.data : undefined;
  const bulkMode: DraftScheduleMode = modeOverride ?? (cadence?.configured ? "cadence" : "specific");
  const nextSlot = cadence?.next_slots?.[0] ?? null;

  const refresh = () => {
    refreshInventory(queryClient);
    void queryClient.invalidateQueries({ queryKey: KEY });
    void queryClient.invalidateQueries({ queryKey: LOGS_KEY });
    void queryClient.invalidateQueries({ queryKey: ["scheduled-draft-cadence"] });
  };

  const saveCadence = useMutation({
    mutationFn: (body: DraftScheduleCadenceBody) => api.automations.saveScheduledDraftCadence(body),
    onSuccess: (res) => {
      const moved = res.reflowed_count ?? 0;
      setNotice(
        moved > 0
          ? `Publishing cadence saved · adjusted ${moved} queued ${moved === 1 ? "draft" : "drafts"}.`
          : "Publishing cadence saved.",
      );
      setError("");
      setEditingCadence(false);
      refresh();
    },
    onError: (err: Error) => setError(err.message),
  });

  const bulkSchedule = useMutation({
    mutationFn: (payload:
      | { ids: string[]; mode: "cadence"; targets: string[] }
      | { ids: string[]; mode: "specific"; at: string; targets: string[] }) =>
      payload.mode === "cadence"
        ? api.automations.bulkScheduleDrafts(payload.ids, payload.targets, { mode: "cadence", timezone })
        : api.automations.bulkScheduleDrafts(payload.ids, payload.targets, { mode: "specific", publishAt: payload.at }),
    onSuccess: (res, variables) => {
      const okCount = res.scheduled?.length ?? 0;
      const errCount = res.failed.length;
      const verb = variables.mode === "cadence" ? "Added" : "Scheduled";
      const suffix = variables.mode === "cadence" ? " to cadence" : "";
      setNotice(
        errCount
          ? `${verb} ${okCount} ${okCount === 1 ? "draft" : "drafts"}${suffix}; ${errCount} could not be scheduled.`
          : `${verb} ${okCount} ${okCount === 1 ? "draft" : "drafts"}${suffix}.`,
      );
      if (errCount) {
        setError(res.failed.map((e) => e.error).join(" "));
      } else {
        setError("");
      }
      setSelected({});
      refresh();
    },
    onError: (err: Error) => setError(err.message),
  });

  const bulkUnschedule = useMutation({
    mutationFn: (ids: string[]) => api.automations.bulkUnscheduleDrafts(ids),
    onSuccess: (res) => {
      const count = res.unscheduled?.length ?? 0;
      setNotice(`Unscheduled ${count} ${count === 1 ? "draft" : "drafts"}.`);
      setError("");
      setSelected({});
      refresh();
    },
    onError: (err: Error) => setError(err.message),
  });

  const unscheduleOne = useMutation({
    mutationFn: (convId: string) => api.draftSchedule.unschedule(convId),
    onSuccess: () => {
      setNotice("Draft unscheduled.");
      setError("");
      refresh();
    },
    onError: (err: Error) => setError(err.message),
  });

  const drafts = draftsQuery.data ?? [];
  const logs = logsQuery.data ?? [];
  const selectedIds = drafts.filter((d) => selected[d.conversation_id]).map((d) => d.conversation_id);
  const busy = bulkSchedule.isPending || bulkUnschedule.isPending || unscheduleOne.isPending || saveCadence.isPending;
  const failedDrafts = drafts.filter((d) => isFailedStatus(d.scheduled_status));

  const toggleMarket = (market: string, checked: boolean) => {
    setMarkets((prev) => (checked ? [...new Set([...prev, market])] : prev.filter((m) => m !== market)));
  };

  const openCadenceEditor = () => {
    setCadenceForm(formFromCadence(cadence));
    setError("");
    setEditingCadence(true);
  };

  const handleSaveCadence = () => {
    const limit = Number(cadenceForm.dailyLimit);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
      setError("Drafts per day must be a whole number between 1 and 100.");
      return;
    }
    if (!cadenceForm.windowStart || !cadenceForm.windowEnd || cadenceForm.windowEnd < cadenceForm.windowStart) {
      setError("Window end time must be at or after the start time.");
      return;
    }
    if (!cadenceForm.weekdays.length) {
      setError("Choose at least one active day for the publishing cadence.");
      return;
    }
    setError("");
    saveCadence.mutate({
      daily_limit: limit,
      window_start: cadenceForm.windowStart,
      window_end: cadenceForm.windowEnd,
      weekdays: cadenceForm.weekdays,
      timezone,
      start_next_day: cadenceForm.startNextDay,
    });
  };

  const handleBulkSchedule = async () => {
    if (!selectedIds.length) return;
    if (!markets.length) {
      setError("Pick at least one marketplace before scheduling.");
      return;
    }
    const marketLabels = markets.map(marketplaceName).join(", ");
    if (bulkMode === "cadence") {
      const slotNote = nextSlot ? ` starting ${formatSlotWhen(nextSlot)}` : "";
      const ok = await confirmDialog(
        `Add ${selectedIds.length} ${selectedIds.length === 1 ? "draft" : "drafts"} to your publishing cadence on ${marketLabels}${slotNote}? Cadence times adjust automatically as drafts change; editing a scheduled draft unschedules it.`,
        { confirmLabel: "Add to cadence" },
      );
      if (!ok) return;
      bulkSchedule.mutate({ ids: selectedIds, mode: "cadence", targets: markets });
      return;
    }

    const parsed = new Date(whenInput);
    if (Number.isNaN(parsed.getTime()) || parsed.getTime() <= Date.now()) {
      setError("Choose a future date and time.");
      return;
    }
    const ok = await confirmDialog(
      `Schedule ${selectedIds.length} ${selectedIds.length === 1 ? "draft" : "drafts"} to publish on ${marketLabels} at ${parsed.toLocaleString()}? Editing a scheduled draft later will unschedule it automatically.`,
      { confirmLabel: "Schedule publish" },
    );
    if (!ok) return;
    bulkSchedule.mutate({ ids: selectedIds, mode: "specific", at: parsed.toISOString(), targets: markets });
  };

  return (
    <PageSection
      title="Scheduled draft publishing"
      description="Opt-in publishing for drafts marked Ready to list. Pin a draft to a specific time or add it to your automatic daily cadence."
    >
      {error ? <PageError message={error} /> : null}
      {notice ? <p role="status" className="text-xs text-muted-foreground">{notice}</p> : null}
      {failedDrafts.length ? (
        <Panel divided={false} className="border-destructive/40 px-4 py-3 text-xs text-destructive-foreground">
          {failedDrafts.length} scheduled {failedDrafts.length === 1 ? "draft" : "drafts"} failed to publish. Review and reschedule below.
        </Panel>
      ) : null}

      <Panel divided={false}>
        <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-0 space-y-0.5">
            <p className="text-sm font-medium text-foreground">Publishing cadence</p>
            <p className="text-xs text-muted-foreground">
              {cadence ? formatCadenceSummary(cadence) : "5/day · 9:00 AM–5:00 PM · Every day · Starts next day"}
              {nextSlot ? ` · Next open slot: ${formatSlotWhen(nextSlot)}` : ""}
            </p>
          </div>
          {editingCadence ? (
            <Button size="xs" variant="ghost" disabled={busy} onClick={() => setEditingCadence(false)}>
              Cancel
            </Button>
          ) : (
            <Button size="xs" variant="outline" disabled={busy} onClick={openCadenceEditor}>
              Edit cadence
            </Button>
          )}
        </div>

        {editingCadence ? (
          <div className="space-y-4 border-t border-border/50 px-4 py-3 text-sm">
            <div className="flex flex-wrap items-end gap-3">
              <FormField label="Drafts per day">
                <Input
                  type="number"
                  min={1}
                  max={100}
                  className="w-24 tabular-nums"
                  aria-label="Drafts per day"
                  value={cadenceForm.dailyLimit}
                  disabled={busy}
                  onChange={(e) => setCadenceForm((prev) => ({ ...prev, dailyLimit: e.target.value }))}
                />
              </FormField>
              <FormField label="Window start">
                <Input
                  type="time"
                  className="w-32 tabular-nums"
                  aria-label="Cadence window start"
                  value={cadenceForm.windowStart}
                  disabled={busy}
                  onChange={(e) => setCadenceForm((prev) => ({ ...prev, windowStart: e.target.value }))}
                />
              </FormField>
              <FormField label="Window end">
                <Input
                  type="time"
                  className="w-32 tabular-nums"
                  aria-label="Cadence window end"
                  value={cadenceForm.windowEnd}
                  disabled={busy}
                  onChange={(e) => setCadenceForm((prev) => ({ ...prev, windowEnd: e.target.value }))}
                />
              </FormField>
            </div>

            <fieldset className="flex flex-col gap-1.5">
              <legend className="mb-1 text-xs font-medium text-muted-foreground">Active days</legend>
              <div className="flex flex-wrap gap-x-4 gap-y-2">
                {WEEKDAY_LABELS.map((label, dayIndex) => (
                  <label key={label} className="inline-flex cursor-pointer items-center gap-1.5 text-sm text-foreground">
                    <Checkbox
                      checked={cadenceForm.weekdays.includes(dayIndex)}
                      disabled={busy}
                      onCheckedChange={(checked) =>
                        setCadenceForm((prev) => ({
                          ...prev,
                          weekdays: checked === true
                            ? [...new Set([...prev.weekdays, dayIndex])].sort((a, b) => a - b)
                            : prev.weekdays.filter((d) => d !== dayIndex),
                        }))
                      }
                    />
                    {label}
                  </label>
                ))}
              </div>
            </fieldset>

            <label className="flex items-center justify-between gap-3">
              <span className="min-w-0">
                <span className="block text-sm font-medium text-foreground">Start on next active day</span>
                <span className="block text-xs text-muted-foreground">
                  Fill tomorrow's slots first instead of remaining slots today. Saving adjusts queued cadence drafts automatically.
                </span>
              </span>
              <Switch
                size="sm"
                checked={cadenceForm.startNextDay}
                disabled={busy}
                aria-label="Start cadence on next active day"
                onCheckedChange={(checked) => setCadenceForm((prev) => ({ ...prev, startNextDay: checked }))}
              />
            </label>

            <div className="flex flex-wrap items-center gap-2">
              <Button size="xs" disabled={busy} onClick={handleSaveCadence}>
                {saveCadence.isPending ? <Spinner size="sm" /> : null}
                Save cadence
              </Button>
              <span className="text-xs text-muted-foreground">Timezone: {timezone}</span>
            </div>
          </div>
        ) : null}
      </Panel>

      {draftsQuery.isLoading ? (
        <Panel divided={false} className="px-4 py-3 text-xs text-muted-foreground">
          <Spinner size="sm" /> Loading scheduled drafts…
        </Panel>
      ) : !drafts.length ? (
        <EmptyRow>
          No drafts marked Ready to list yet. Open a draft and choose Schedule… above its form.
        </EmptyRow>
      ) : (
        <Panel divided={false}>
          <div className="flex flex-wrap items-end gap-3 border-b border-border/50 px-4 py-3 text-xs">
            <div className="flex flex-col gap-1">
              <span className="text-muted-foreground">Schedule mode</span>
              <ToggleGroup
                aria-label="Bulk schedule mode"
                value={[bulkMode]}
                onValueChange={(next) => {
                  const chosen = next[0];
                  if (chosen === "cadence" || chosen === "specific") {
                    setError("");
                    setModeOverride(chosen);
                  }
                }}
              >
                <Toggle value="cadence" disabled={busy}>Cadence</Toggle>
                <Toggle value="specific" disabled={busy}>Specific time</Toggle>
              </ToggleGroup>
            </div>
            {bulkMode === "specific" ? (
              <label className="flex flex-col gap-1">
                Publish date and time
                <Input
                  type="datetime-local"
                  className="w-52"
                  aria-label="Bulk schedule publish date and time"
                  value={whenInput}
                  disabled={busy}
                  onChange={(event) => setWhenInput(event.target.value)}
                />
              </label>
            ) : (
              <div className="flex flex-col gap-1 py-1">
                <span className="text-muted-foreground">Next open slot</span>
                <span className="font-medium text-foreground tabular-nums">
                  {nextSlot ? formatSlotWhen(nextSlot) : "Auto-assigned"}
                </span>
              </div>
            )}
            <fieldset className="flex flex-col gap-1">
              <legend className="text-muted-foreground">Marketplaces</legend>
              <div className="flex flex-wrap items-center gap-3 pt-1">
                {SCHEDULE_MARKETPLACES.map((market) => (
                  <label key={market} className="inline-flex cursor-pointer items-center gap-1.5 text-foreground">
                    <Checkbox
                      checked={markets.includes(market)}
                      disabled={busy}
                      onCheckedChange={(checked) => toggleMarket(market, checked === true)}
                    />
                    {marketplaceName(market)}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="xs" disabled={busy || !selectedIds.length} onClick={() => void handleBulkSchedule()}>
                {bulkSchedule.isPending ? <Spinner size="sm" /> : <CalendarClockIcon className="size-3.5" />}
                {bulkMode === "cadence"
                  ? `Add to cadence (${selectedIds.length})`
                  : `Schedule selected (${selectedIds.length})`}
              </Button>
              <Button
                size="xs"
                variant="outline"
                disabled={busy || !selectedIds.length}
                onClick={() => bulkUnschedule.mutate(selectedIds)}
              >
                Unschedule selected
              </Button>
            </div>
          </div>

          <ul className="divide-y divide-border/50">
            {drafts.map((draft) => (
              <li key={draft.conversation_id} className="flex flex-col gap-2 px-4 py-2.5 text-sm sm:flex-row sm:items-center sm:gap-x-4">
                <label className="flex min-w-0 flex-1 cursor-pointer items-start gap-2.5">
                  <Checkbox
                    checked={Boolean(selected[draft.conversation_id])}
                    disabled={busy}
                    onCheckedChange={(checked) =>
                      setSelected((prev) => ({ ...prev, [draft.conversation_id]: checked === true }))
                    }
                  />
                  <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span className="truncate font-medium text-foreground">{draft.title || draft.conversation_id}</span>
                    <span
                      className={
                        isFailedStatus(draft.scheduled_status)
                          ? "text-xs text-destructive-foreground sm:truncate"
                          : "text-xs text-muted-foreground sm:truncate"
                      }
                    >
                      {statusSummary(draft)}
                    </span>
                  </span>
                </label>
                <div className="flex items-center gap-2 pl-6 sm:pl-0">
                  <Button type="button" size="xs" variant="outline" onClick={() => onOpenListing(draft.conversation_id)}>
                    Open listing
                    <ArrowRightIcon />
                  </Button>
                  {draft.scheduled_publish_at || isFailedStatus(draft.scheduled_status) ? (
                    <Button
                      type="button"
                      size="xs"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => unscheduleOne.mutate(draft.conversation_id)}
                    >
                      Unschedule
                    </Button>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      {logs.length ? (
        <Collapsible>
          <CollapsibleTrigger className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground">
            <ChevronDownIcon className="size-3.5" />
            Scheduled publish history ({logs.length})
          </CollapsibleTrigger>
          <CollapsiblePanel className="mt-2">
            <Panel>
              {logs.map((entry) => (
                <div key={entry.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-xs">
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-medium text-foreground">
                      {entry.title || entry.conversation_id} · {entry.marketplaces.map(marketplaceName).join(", ")}
                    </p>
                    <p className={isFailedStatus(entry.status) ? "text-destructive-foreground" : "text-muted-foreground"}>
                      {historyStatusLabel(entry.status)}
                      {entry.error ? ` · ${entry.error}` : ""}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="tabular-nums text-muted-foreground">{formatWhen(entry.created_at)}</span>
                    {entry.conversation_id ? (
                      <Button type="button" size="xs" variant="outline" onClick={() => onOpenListing(entry.conversation_id)}>
                        Open listing
                        <ArrowRightIcon />
                      </Button>
                    ) : null}
                  </div>
                </div>
              ))}
            </Panel>
          </CollapsiblePanel>
        </Collapsible>
      ) : null}
    </PageSection>
  );
}
