/**
 * Per-draft "Ready to list" toggle and future publish scheduler, opened from
 * the listing's actions. It is offered only on a draft that is not live (or
 * one already scheduled, so it can be unscheduled).
 *
 * Sellers can either pin a draft to a specific date and time or add it to
 * their automatic daily publishing cadence. Editing a scheduled draft
 * automatically unschedules it so stale revisions are never published.
 *
 * A draft that still needs work ("Needs model photo") can be put on hold
 * instead of breaking its title: it can't be marked ready or scheduled until
 * the hold is cleared, and holding a scheduled draft unschedules it.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarClockIcon, PauseIcon } from "lucide-react";

import { api } from "../api/client";
import { refreshInventory } from "../api/inventoryRefresh";
import { scheduledDraftCadenceQuery, scheduledDraftsQuery } from "../api/pageQueries";
import type { DraftScheduleMode } from "../api/automations";
import { confirmDialog } from "../ui/confirmDialog";
import { browserTimezone } from "./automationsFormat";
import { formatCadenceSummary, formatSlotWhen } from "./draftCadenceFormat";
import { marketplaceName } from "./marketplaceNames";
import { Button } from "./ui/button";
import { Checkbox } from "./ui/checkbox";
import { Dialog, DialogDescription, DialogHeader, DialogPanel, DialogPopup, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";
import { Toggle, ToggleGroup } from "./ui/toggle-group";
import { useListingSessionActive } from "./listingSession";

const MARKETS = ["ebay", "etsy", "poshmark", "mercari", "depop"] as const;

function defaultFuture(): string {
  const next = new Date(Date.now() + 60 * 60_000);
  next.setSeconds(0, 0);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${next.getFullYear()}-${pad(next.getMonth() + 1)}-${pad(next.getDate())}T${pad(next.getHours())}:${pad(next.getMinutes())}`;
}

function useDraftSchedule(convId: string) {
  const sessionActive = useListingSessionActive();
  return useQuery({
    queryKey: ["draft-schedule", convId],
    queryFn: () => api.draftSchedule.get(convId),
    enabled: sessionActive,
  });
}

/** "Scheduled · Dec 1, 9:00 AM": short enough for a toolbar button. */
function shortWhen(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

/**
 * The listing's scheduling entry point. `draft` is false once the item is live
 * or sold anywhere; a schedule already set still shows, so it can be cancelled.
 */
export function useDraftScheduleEntry(convId: string, draft: boolean, ebayAdRate?: string) {
  const [open, setOpen] = useState(false);
  const state = useDraftSchedule(convId).data;
  const scheduledAt = state?.scheduled_publish_at ?? null;
  const available = typeof state?.ready_to_list === "boolean" && (draft || Boolean(scheduledAt));
  const label = state?.draft_hold_reason ? "On hold" : scheduledAt ? `Scheduled · ${shortWhen(scheduledAt)}` : "Schedule…";
  const dialog = (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogPopup className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Schedule publishing</DialogTitle>
          <DialogDescription>Add this draft to your daily cadence or pick a specific time.</DialogDescription>
        </DialogHeader>
        <DialogPanel>
          <DraftScheduleControl convId={convId} ebayAdRate={ebayAdRate} />
        </DialogPanel>
      </DialogPopup>
    </Dialog>
  );
  return { available, scheduled: Boolean(scheduledAt), label, open: () => setOpen(true), dialog };
}

function DraftScheduleControl({ convId, ebayAdRate }: { convId: string; ebayAdRate?: string }) {
  const queryClient = useQueryClient();
  const timezone = browserTimezone();
  const scheduleQuery = useDraftSchedule(convId);
  const cadenceQuery = useQuery(scheduledDraftCadenceQuery(timezone));
  const [modeOverride, setModeOverride] = useState<DraftScheduleMode | null>(null);
  const [whenInput, setWhenInput] = useState(defaultFuture);
  const [markets, setMarkets] = useState<string[]>(["poshmark"]);
  const [holdReason, setHoldReason] = useState("");
  const [error, setError] = useState("");

  const cadence = cadenceQuery.data && typeof cadenceQuery.data.daily_limit === "number" ? cadenceQuery.data : undefined;
  const mode: DraftScheduleMode = modeOverride ?? (cadence?.configured ? "cadence" : "specific");
  const nextSlot = cadence?.next_slots?.[0] ?? null;

  const refresh = () => {
    refreshInventory(queryClient);
    void queryClient.invalidateQueries({ queryKey: ["draft-schedule", convId] });
    void queryClient.invalidateQueries({ queryKey: scheduledDraftsQuery.queryKey });
    void queryClient.invalidateQueries({ queryKey: ["scheduled-draft-cadence"] });
  };

  const setReady = useMutation({
    mutationFn: (ready: boolean) => api.draftSchedule.setReady(convId, ready),
    onSuccess: () => { setError(""); refresh(); },
    onError: (err: Error) => setError(err.message),
  });

  const schedule = useMutation({
    mutationFn: (payload:
      | { mode: "cadence"; targets: string[]; adRate?: string }
      | { mode: "specific"; at: string; targets: string[]; adRate?: string }) =>
      payload.mode === "cadence"
        ? api.draftSchedule.schedule(convId, {
            mode: "cadence",
            marketplaces: payload.targets,
            confirmedEbayAdRate: payload.adRate,
            timezone,
          })
        : api.draftSchedule.schedule(convId, {
            mode: "specific",
            publishAt: payload.at,
            marketplaces: payload.targets,
            confirmedEbayAdRate: payload.adRate,
          }),
    onSuccess: () => { setError(""); refresh(); },
    onError: (err: Error) => setError(err.message),
  });

  const hold = useMutation({
    mutationFn: (reason: string | null) => api.draftSchedule.setHold(convId, reason),
    onSuccess: () => { setError(""); setHoldReason(""); refresh(); },
    onError: (err: Error) => setError(err.message),
  });

  const unschedule = useMutation({
    mutationFn: () => api.draftSchedule.unschedule(convId),
    onSuccess: () => { setError(""); refresh(); },
    onError: (err: Error) => setError(err.message),
  });

  const state = scheduleQuery.data;
  const busy = setReady.isPending || schedule.isPending || unschedule.isPending || hold.isPending;

  const handleSchedule = async () => {
    if (!markets.length) {
      setError("Choose at least one marketplace.");
      return;
    }
    const adRate = markets.includes("ebay") ? ebayAdRate : undefined;
    const marketLabels = markets.map(marketplaceName).join(", ");
    const adNote = adRate ? `\n\nConfirm eBay ad rate of ${adRate}% on attributed sales.` : "";

    if (mode === "cadence") {
      const slotNote = nextSlot ? ` Next open slot: ${formatSlotWhen(nextSlot)}.` : "";
      const ok = await confirmDialog(
        `Add this draft to your publishing cadence on ${marketLabels}?${slotNote} Cadence times adjust automatically as other drafts change; editing this draft unschedules it.${adNote}`,
        { confirmLabel: "Add to cadence" },
      );
      if (!ok) return;
      schedule.mutate({ mode: "cadence", targets: markets, adRate });
      return;
    }

    const parsed = new Date(whenInput);
    if (Number.isNaN(parsed.getTime()) || parsed.getTime() <= Date.now()) {
      setError("Choose a future publish date and time.");
      return;
    }
    const ok = await confirmDialog(
      `Schedule this draft to publish on ${marketLabels} at ${parsed.toLocaleString()}? If you edit this draft before then, Anteroom will unschedule it automatically.${adNote}`,
      { confirmLabel: "Schedule publish" },
    );
    if (!ok) return;
    schedule.mutate({ mode: "specific", at: parsed.toISOString(), targets: markets, adRate });
  };

  if (scheduleQuery.isLoading || !state || typeof state.ready_to_list !== "boolean") return null;
  const heldFor = state.draft_hold_reason ?? null;

  return (
    <div className="space-y-3 text-sm">
      {heldFor ? (
        <div role="status" className="flex items-center justify-between gap-3">
          <span className="min-w-0">
            <span className="block font-medium text-warning-foreground">On hold</span>
            <span className="block break-words text-muted-foreground text-xs">{heldFor}</span>
          </span>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => hold.mutate(null)}>
            {hold.isPending ? <Spinner size="sm" /> : null}
            Clear hold
          </Button>
        </div>
      ) : (
        <form
          className="space-y-1.5"
          onSubmit={(event) => {
            event.preventDefault();
            const reason = holdReason.trim();
            if (!reason) {
              setError("Say what this draft still needs, like Needs model photo.");
              return;
            }
            hold.mutate(reason);
          }}
        >
          <label htmlFor={`draft-hold-${convId}`} className="block font-medium text-muted-foreground text-xs">
            Hold this draft
          </label>
          <div className="flex items-center gap-2">
            <Input
              id={`draft-hold-${convId}`}
              className="min-w-0 flex-1"
              placeholder="Needs model photo"
              maxLength={120}
              value={holdReason}
              disabled={busy}
              onChange={(event) => setHoldReason(event.target.value)}
            />
            <Button type="submit" size="sm" variant="outline" disabled={busy}>
              {hold.isPending ? <Spinner size="sm" /> : <PauseIcon className="size-3.5" />}
              Hold
            </Button>
          </div>
          <p className="text-muted-foreground text-xs">Keeps it out of scheduling until you clear it.</p>
        </form>
      )}

      <label className="flex items-center justify-between gap-3 border-t pt-3">
        <span className="min-w-0">
          <span className="block font-medium text-foreground">Ready to list</span>
          <span className="block text-muted-foreground text-xs">
            {heldFor ? "Clear the hold to mark it ready." : "Turn on once you've reviewed the draft."}
          </span>
        </span>
        <Switch
          size="sm"
          checked={state.ready_to_list}
          disabled={busy || Boolean(heldFor)}
          aria-label="Mark draft ready to list"
          onCheckedChange={(checked) => setReady.mutate(checked)}
        />
      </label>

      {error ? <p role="alert" className="text-destructive-foreground">{error}</p> : null}

      {state.scheduled_publish_at ? (
        <div className="space-y-2 border-t pt-3">
          <p className="font-medium text-foreground">
            {state.scheduled_mode === "cadence" ? "In cadence · " : ""}
            Scheduled for {new Date(state.scheduled_publish_at).toLocaleString()} on{" "}
            {state.scheduled_marketplaces.map(marketplaceName).join(", ")}
          </p>
          <p className="text-muted-foreground text-xs">
            {state.scheduled_mode === "cadence"
              ? "Time adjusts automatically as other drafts change. Editing this draft unschedules it."
              : "Editing this draft unschedules it, so unreviewed changes never go live."}
          </p>
          {(state.scheduled_status === "failed" || state.scheduled_status === "needs_review") && state.scheduled_error ? (
            <p className="text-destructive-foreground">Last publish error: {state.scheduled_error}</p>
          ) : null}
          <Button size="sm" variant="outline" disabled={busy} onClick={() => unschedule.mutate()}>
            {unschedule.isPending ? <Spinner size="sm" /> : null}
            Unschedule
          </Button>
        </div>
      ) : state.ready_to_list ? (
        <div className="space-y-3 border-t pt-3">
          <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <legend className="mb-2 font-medium text-muted-foreground text-xs">Marketplaces</legend>
            {MARKETS.map((market) => (
              <label key={market} className="inline-flex cursor-pointer items-center gap-1.5 text-foreground">
                <Checkbox
                  checked={markets.includes(market)}
                  disabled={busy}
                  onCheckedChange={(checked) =>
                    setMarkets((prev) => (checked === true ? [...new Set([...prev, market])] : prev.filter((m) => m !== market)))
                  }
                />
                {marketplaceName(market)}
              </label>
            ))}
          </fieldset>

          <div className="space-y-2">
            <span className="block font-medium text-muted-foreground text-xs">Schedule</span>
            <ToggleGroup
              aria-label="Schedule mode"
              value={[mode]}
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

          {mode === "cadence" ? (
            <div className="space-y-2.5">
              <div className="space-y-0.5 text-xs">
                <p className="font-medium text-foreground tabular-nums">
                  {nextSlot ? `Next open slot: ${formatSlotWhen(nextSlot)}` : "Assigns the next open cadence slot"}
                </p>
                {cadence ? (
                  <p className="text-muted-foreground">{formatCadenceSummary(cadence)}</p>
                ) : null}
              </div>
              <Button size="sm" disabled={busy} onClick={() => void handleSchedule()}>
                {schedule.isPending ? <Spinner size="sm" /> : <CalendarClockIcon className="size-3.5" />}
                Add to cadence
              </Button>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Input
                type="datetime-local"
                className="w-52"
                aria-label="Scheduled publish time"
                value={whenInput}
                disabled={busy}
                onChange={(e) => setWhenInput(e.target.value)}
              />
              <Button size="sm" disabled={busy} onClick={() => void handleSchedule()}>
                {schedule.isPending ? <Spinner size="sm" /> : <CalendarClockIcon className="size-3.5" />}
                Schedule publish
              </Button>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}
