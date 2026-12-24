/**
 * Every automation in one list: scheduled tasks the seller confirms before
 * they delist, relist, regenerate or change a price; eBay offers; and Poshmark
 * sharing and offers to likers. Each kind keeps its own backend. New
 * automation picks a kind, then shows its form in the same side panel.
 */
import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDownIcon, ChevronLeftIcon, ChevronRightIcon, EllipsisIcon, PlusIcon } from "lucide-react";

import { OfferAnalytics } from "./OfferAnalytics";
import { api } from "../api/client";
import { automationApprovalsQuery, automationGapsQuery, automationsQuery, ebayOffersQuery, promotionAutomationsQuery } from "../api/pageQueries";
import type { Automation, AutomationApproval, AutomationDraft, AutomationPreview, AutomationRun, BulkApprovalResult, RelistGap } from "../api/automations";
import type { PromotionAutomation } from "../api/promotions";
import { confirmDialog } from "../ui/confirmDialog";
import { BULK_APPROVE_LIMIT, BULK_DISMISS_LIMIT, chunkApprovals } from "./approvalBulk";
import { Button } from "./ui/button";
import { Checkbox } from "./ui/checkbox";
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from "./ui/collapsible";
import { Input } from "./ui/input";
import { Menu, MenuItem, MenuPopup, MenuSeparator, MenuTrigger } from "./ui/menu";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { Sheet, SheetPopup, SheetTitle } from "./ui/sheet";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";
import { Textarea } from "./ui/textarea";
import { PromotionDetails, PromotionEditor, confirmPromotionOn, usePromotionAutomations } from "./MarketplaceAutomations";
import { AutoRelistSection } from "./AutoRelistSection";
import { ScheduledDraftsSection } from "./ScheduledDraftsSection";
import { AUTOMATION_KINDS, ebayOffersRow, promotionRow, scheduledRow, type AutomationKind, type AutomationRowView } from "./automationRows";
import { emptyPromotionForm, formFromAutomation, type PromotionAutomationForm } from "./promotionAutomationsFormat";
import { EbayOffersSettings } from "./settings/EbayOffersSettings";
import { marketplaceName } from "./marketplaceNames";
import {
  EmptyRow, FormError, FormField, ListRow, PageError, PageHeader, PageNote, PageSection, Panel, RowList, ScrollableList,
  WorkspacePage,
} from "./WorkspacePage";
import { useWorkspaceRuntime } from "../app/runtime";
import {
  AUTOMATION_MARKETPLACES,
  WEEKDAY_LABELS,
  approvalActionLabel,
  approvalChangeLines,
  bodyFromForm,
  emptyForm,
  formFromDraft,
  formatRunTime,
  listedSourceLabel,
  money,
  type AutomationForm,
} from "./automationsFormat";

const LIST_KEY = automationsQuery.queryKey;
const APPROVAL_KEY = automationApprovalsQuery.queryKey;
const GAP_KEY = automationGapsQuery.queryKey;

function Check({
  label, checked, onChange,
}: { label: string; checked: boolean; onChange: (checked: boolean) => void }) {
  return (
    <label className="inline-flex min-h-7 cursor-pointer items-center gap-2 text-sm text-foreground">
      <Checkbox checked={checked} onCheckedChange={(next) => onChange(next === true)} />
      {label}
    </label>
  );
}

/** A labelled row of checkboxes. */
function CheckGroup({ label, children }: { label: string; children: ReactNode }) {
  return (
    <fieldset className="flex min-w-0 flex-col gap-1.5">
      <legend className="mb-1.5 text-xs font-medium text-muted-foreground">{label}</legend>
      <div className="flex flex-wrap gap-x-5 gap-y-1">{children}</div>
    </fieldset>
  );
}

function Choice<T extends string>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: readonly { value: T; label: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <Select value={value} onValueChange={(next) => onChange(next as T)}>
      <SelectTrigger aria-label={label}>
        <SelectValue>{options.find((option) => option.value === value)?.label}</SelectValue>
      </SelectTrigger>
      <SelectPopup>
        {options.map((option) => <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>)}
      </SelectPopup>
    </Select>
  );
}

function formFromTask(task: Automation): AutomationForm {
  return formFromDraft({
    name: task.name,
    prompt: task.prompt || "",
    timezone: task.timezone,
    schedule: task.schedule,
    filters: task.filters,
    actions: task.actions,
    marketplaces: task.marketplaces,
    price_repeat: task.price_repeat,
    issues: [],
    ready: task.status !== "draft",
  });
}

/** What the side panel shows: the type picker, one kind's form, or a record's runs. */
type PanelContent =
  | { kind: "pick" }
  | { kind: "edit"; task: Automation | null; picked?: boolean }
  | { kind: "history"; task: Automation; runs: AutomationRun[] }
  | { kind: "ebay_offers"; picked?: boolean }
  | { kind: "promotion"; form: PromotionAutomationForm; picked?: boolean }
  | { kind: "promotion_details"; row: PromotionAutomation };
type PanelState = PanelContent & { key: number };

const EBAY_KEY = ebayOffersQuery.queryKey;
const PROMOTION_KEY = promotionAutomationsQuery.queryKey;

export function AutomationsPage({ onOpenListing }: { onOpenListing: (id: string) => void }) {
  const queryClient = useQueryClient();
  const { features, hosted } = useWorkspaceRuntime();
  const hasEbayOffers = features.has("ebay_offers");
  const hasPromotions = features.has("marketplace_sessions");
  const list = useQuery(automationsQuery);
  const approvals = useQuery(automationApprovalsQuery);
  const gaps = useQuery(automationGapsQuery);
  const ebay = useQuery({ ...ebayOffersQuery, enabled: hasEbayOffers });
  const promotions = usePromotionAutomations(hasPromotions);
  const [panel, setPanel] = useState<PanelState | null>(null);
  const [panelOpen, setPanelOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [selectedApprovals, setSelectedApprovals] = useState<string[]>([]);

  const openPanel = (next: PanelContent) => {
    setPanel((current) => ({ ...next, key: (current?.key ?? 0) + 1 }));
    setPanelOpen(true);
  };
  const pick = (kind: AutomationKind) => {
    if (kind === "scheduled") openPanel({ kind: "edit", task: null, picked: true });
    else if (kind === "ebay_offers") openPanel({ kind: "ebay_offers", picked: true });
    else openPanel({ kind: "promotion", form: emptyPromotionForm(kind), picked: true });
  };

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: LIST_KEY });
    void queryClient.invalidateQueries({ queryKey: APPROVAL_KEY });
    void queryClient.invalidateQueries({ queryKey: GAP_KEY });
    void queryClient.invalidateQueries({ queryKey: EBAY_KEY });
    void queryClient.invalidateQueries({ queryKey: PROMOTION_KEY });
    void queryClient.invalidateQueries({ queryKey: ["home"] });
  };

  /** Runs one change for one row, keeping the row's switch busy until it lands. */
  const change = (key: string, work: () => Promise<unknown>) => {
    setError("");
    setBusy(key);
    void work()
      .then(refresh)
      .catch((err: Error) => setError(err.message))
      .finally(() => setBusy(null));
  };

  /** The row switch: on resumes a paused automation, off pauses it. Neither runs anything now. */
  const setActive = (task: Automation, on: boolean) => {
    change(`scheduled:${task.id}`, () => (on ? api.automations.resume(task.id) : api.automations.pause(task.id)));
  };
  /** eBay offers turn on from their form, where the seller picks listings and a discount. Off pauses every rule. */
  const setEbayOffers = (on: boolean) => {
    if (on) openPanel({ kind: "ebay_offers" });
    else change("ebay_offers", () => api.ebayOffers.pause());
  };
  /** Sharing and offers to likers turn on only after the seller reads what they will do. */
  const setPromotion = (row: PromotionAutomation, on: boolean) => {
    change(`promotion:${row.id}`, async () => {
      if (!on) return api.promotionAutomations.pause(row.id);
      if (await confirmPromotionOn(row)) return api.promotionAutomations.enable(row.id);
      return null;
    });
  };
  /** On the web the eBay sign-in opens in a new tab; the Mac opens it itself. */
  const connectEbay = () => change("ebay_offers", async () => {
    const result = await api.directConnections.connect("ebay");
    if (hosted) window.open(result.authorizeUrl, "_blank", "noopener,noreferrer");
  });
  const remove = async (task: Automation) => {
    const ok = await confirmDialog(`Delete “${task.name}”? Its run history goes with it.`, {
      variant: "destructive", confirmLabel: "Delete",
    });
    if (!ok) return;
    await api.automations.remove(task.id).then(refresh).catch((err: Error) => setError(err.message));
  };
  const removePromotion = async (row: PromotionAutomation) => {
    const ok = await confirmDialog(`Delete “${row.name}”? Its activity log goes with it.`, { variant: "destructive", confirmLabel: "Delete" });
    if (!ok) return;
    await api.promotionAutomations.remove(row.id).then(refresh).catch((err: Error) => setError(err.message));
  };
  const run = (task: Automation, dryRun: boolean) => {
    setError("");
    void api.automations.run(task.id, dryRun).then((result) => {
      openPanel({ kind: "history", task, runs: [result] });
      refresh();
    }).catch((err: Error) => setError(err.message));
  };
  const showHistory = (task: Automation) => {
    void api.automations.history(task.id).then((result) => {
      openPanel({ kind: "history", task, runs: result.runs });
    }).catch((err: Error) => setError(err.message));
  };

  // Approving runs a marketplace action. Offers and sharing need the seller's marketplace sessions.
  const canApprove = features.has("marketplace_actions");
  const approve = async (row: AutomationApproval) => {
    const where = row.marketplaces.length ? row.marketplaces.map(marketplaceName).join(", ") : "the marketplaces this task names";
    const label = approvalActionLabel(row.action);
    const ok = await confirmDialog(`${label} “${row.title || "this listing"}” on ${where}? This approval makes one attempt per marketplace.`, { confirmLabel: label });
    if (!ok) return;
    setError("");
    try {
      const result = await api.automations.approve(row);
      const notice = result.result?.state || result.result?.error
        || (Array.isArray(result.result?.detail) ? result.result.detail.find((item) => item.detail?.warning)?.detail?.warning : undefined);
      if (notice) setError(`${row.title || "Listing"}: ${notice}`);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      refresh();
      setSelectedApprovals((current) => current.filter((id) => id !== row.id));
    }
  };
  const dismiss = async (row: AutomationApproval) => {
    const ok = await confirmDialog(
      `Dismiss this proposal for “${row.title || row.conversation_id}”? Nothing changes on any marketplace.`,
      { confirmLabel: "Dismiss" },
    );
    if (!ok) return;
    setError("");
    setBusy(`approval:${row.id}`);
    try {
      await api.automations.dismiss(row);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
      refresh();
      setSelectedApprovals((current) => current.filter((id) => id !== row.id));
    }
  };

  const waiting = approvals.data ?? [];
  const selectedRows = waiting.filter((row) => selectedApprovals.includes(row.id));
  const toggleSelected = (row: AutomationApproval, on: boolean) => {
    setSelectedApprovals((current) => on
      ? [...new Set([...current, row.id])]
      : current.filter((id) => id !== row.id));
  };
  const toggleAll = (on: boolean) => {
    setSelectedApprovals(on ? waiting.map((row) => row.id) : []);
  };
  const bulkDismiss = async () => {
    if (!selectedRows.length) return;
    const list = selectedRows.map((row) => `“${row.title || row.conversation_id}” (${row.marketplaces.map(marketplaceName).join(", ")})`).join(", ");
    const ok = await confirmDialog(
      `Dismiss ${selectedRows.length} ${selectedRows.length === 1 ? "proposal" : "proposals"} for ${list}? Nothing changes on any marketplace.`,
      { confirmLabel: `Dismiss ${selectedRows.length}` },
    );
    if (!ok) return;
    setError("");
    try {
      for (const chunk of chunkApprovals(selectedRows, BULK_DISMISS_LIMIT)) {
        await api.automations.bulkDismiss(chunk);
      }
      setSelectedApprovals([]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      refresh();
    }
  };
  const bulkApprove = async () => {
    if (!selectedRows.length) return;
    const list = selectedRows.map((row) => `${approvalActionLabel(row.action)} “${row.title || row.conversation_id}” on ${row.marketplaces.map(marketplaceName).join(", ")}`).join("; ");
    const ok = await confirmDialog(
      `Approve ${selectedRows.length} reviewed ${selectedRows.length === 1 ? "action" : "actions"}? ${list}. Each makes one attempt per marketplace.`,
      { confirmLabel: `Approve ${selectedRows.length}` },
    );
    if (!ok) return;
    setError("");
    try {
      const results: BulkApprovalResult[] = [];
      for (const chunk of chunkApprovals(selectedRows, BULK_APPROVE_LIMIT)) {
        const { results: chunkResults } = await api.automations.bulkApprove(chunk);
        results.push(...chunkResults);
      }
      const failed = results.filter((entry) => !entry.ok);
      if (failed.length) {
        const row = selectedRows.find((item) => item.id === failed[0].approval_id);
        setError(`${failed.length} ${failed.length === 1 ? "approval" : "approvals"} could not run${row ? ` (${row.title || row.conversation_id})` : ""}: ${failed[0].error || "Review a new proposal."}`);
      }
      setSelectedApprovals([]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      refresh();
    }
  };
  const down = gaps.data ?? [];
  const tasks = list.data ?? [];
  const sharing = hasPromotions ? promotions.data?.automations ?? [] : [];
  const ebayStatus = hasEbayOffers ? ebay.data : undefined;
  const loading = list.isLoading || (hasEbayOffers && ebay.isLoading) || (hasPromotions && promotions.isLoading);
  const listError = list.error || (hasPromotions ? promotions.error : null) || (hasEbayOffers ? ebay.error : null);
  const kinds = AUTOMATION_KINDS.filter((item) => (item.kind === "ebay_offers" ? hasEbayOffers
    : item.kind === "share" || item.kind === "offer" || item.kind === "bundle_offer" || item.kind === "follow" ? hasPromotions : true));
  const empty = !tasks.length && !ebayStatus && !sharing.length;

  const panelBack = panel && "picked" in panel && panel.picked ? () => openPanel({ kind: "pick" }) : undefined;

  return (
    <WorkspacePage>
      <h1 className="sr-only">Automations</h1>
      <PageHeader
        description="Schedule price drops, relists, offers, sharing and follows."
        actions={(
          <Button size="sm" onClick={() => openPanel({ kind: "pick" })}>
            <PlusIcon />
            New automation
          </Button>
        )}
      />

      {error ? <PageError message={error} /> : null}

      {waiting.length ? (
        <PageSection
          title="Waiting for approval"
          description="Review each item, action and marketplace before approving one attempt."
          actions={waiting.length ? <>
            <label className="inline-flex min-h-7 cursor-pointer items-center gap-2 text-xs text-muted-foreground">
              <Checkbox aria-label="Select all awaiting approvals" checked={waiting.every((row) => selectedApprovals.includes(row.id))}
                onCheckedChange={(next) => toggleAll(next === true)} />
              Select all
            </label>
            {selectedRows.length ? <>
              <Button size="sm" variant="outline" disabled={!canApprove} aria-describedby={canApprove ? undefined : "bulk-approve-reason"} onClick={() => void bulkApprove()}>
                Approve selected ({selectedRows.length})
              </Button>
              <Button size="sm" variant="ghost" onClick={() => void bulkDismiss()}>
                Dismiss selected ({selectedRows.length})
              </Button>
              {!canApprove ? <span id="bulk-approve-reason" className="basis-full text-xs text-muted-foreground">Approving marketplace actions isn't available in your account yet. Selected items can still be dismissed.</span> : null}
            </> : null}
          </> : undefined}
        >
          <RowList scrollable label="Items waiting for approval">
            {waiting.map((row) => (
              <li key={row.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5 text-sm">
                <Checkbox aria-label={`Select ${row.title || row.conversation_id}`} checked={selectedApprovals.includes(row.id)}
                  onCheckedChange={(next) => toggleSelected(row, next === true)} />
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <span className="truncate text-foreground">{row.title || row.conversation_id}</span>
                  <span className="truncate text-xs text-muted-foreground">
                    {[approvalActionLabel(row.action),
                      row.marketplaces.map(marketplaceName).join(", "), "Awaiting approval"].filter(Boolean).join(" · ")}
                  </span>
                  {approvalChangeLines(row.changes).map((line, index) => (
                    <span key={`${row.id}-change-${index}`} className="break-words text-xs text-muted-foreground">{line}</span>
                  ))}
                </span>
                {Object.entries(row.targets || {}).map(([name, target]) => target.url ? (
                  <a key={name} href={target.url} target="_blank" rel="noreferrer" className="text-xs text-muted-foreground underline">
                    {marketplaceName(name)} listing
                  </a>
                ) : null)}
                <Button size="sm" variant="ghost" onClick={() => onOpenListing(row.conversation_id)}>Open item</Button>
                <Button
                  size="sm"
                  disabled={!canApprove}
                  variant="outline"
                  aria-describedby={canApprove ? undefined : `approval-reason-${row.id}`}
                  onClick={() => void approve(row)}
                >
                  Review and approve
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy === `approval:${row.id}`}
                  onClick={() => void dismiss(row)}
                >
                  {busy === `approval:${row.id}` ? "Dismissing…" : "Dismiss"}
                </Button>
                {!canApprove ? (
                  <p id={`approval-reason-${row.id}`} className="basis-full text-xs text-muted-foreground">Approving marketplace actions isn't available in your account yet. This item stays waiting.</p>
                ) : null}
              </li>
            ))}
          </RowList>
        </PageSection>
      ) : null}

      {down.length ? (
        <PageSection title="Taken down, not relisted yet">
          <RowList scrollable label="Items taken down, not relisted yet">
            {down.map((gap: RelistGap) => (
              <ListRow
                key={gap.id}
                title={gap.title || gap.conversation_id}
                meta={[marketplaceName(gap.marketplace), gap.error].filter(Boolean).join(" · ")}
                valueHint="Open item"
                onClick={() => onOpenListing(gap.conversation_id)}
              />
            ))}
          </RowList>
        </PageSection>
      ) : null}

      <PageSection title="Your automations" aria-label="Your automations">
        {listError ? <PageError message={`Could not read automations: ${(listError as Error).message}`} /> : null}
        {loading ? (
          <Panel aria-busy="true" aria-label="Reading automations">
            {[0, 1].map((index) => (
              <div key={index} className="flex items-center gap-4 px-4 py-3">
                <span className="flex flex-1 flex-col gap-1.5">
                  <Skeleton className="h-3.5 w-40" />
                  <Skeleton className="h-3 w-64 max-w-full" />
                </span>
                <Skeleton className="h-4 w-8" />
              </div>
            ))}
          </Panel>
        ) : empty ? (
          listError ? null : <EmptyRow>No automations yet. Use New automation to schedule a price drop, relist or offer.</EmptyRow>
        ) : (
          <Panel divided={false}>
            <div
              aria-hidden="true"
              className="hidden items-center gap-4 border-b border-border/50 px-4 py-2 text-xs font-medium text-muted-foreground @2xl/page:flex"
            >
              <span className="flex-1">Automation</span>
              <span className="w-36">Type</span>
              <span className="w-28">Last run</span>
              <span className="w-28">Next run</span>
              <span className="w-24 text-center">On</span>
              <span className="w-7" />
            </div>
            <ScrollableList label="Automation rows">
              <ul className="divide-y divide-border/50">
                {tasks.map((task) => {
                  const view = scheduledRow(task);
                  return (
                    <AutomationRow
                      key={view.key}
                      view={view}
                      busy={busy === view.key}
                      onOpen={() => openPanel({ kind: "edit", task })}
                      onToggle={(on) => setActive(task, on)}
                      menu={(
                        <>
                          <MenuItem onClick={() => openPanel({ kind: "edit", task })}>Edit</MenuItem>
                          {task.status !== "draft" ? (
                            <>
                              <MenuItem onClick={() => run(task, true)}>Dry run</MenuItem>
                              <MenuItem onClick={() => run(task, false)}>Run now</MenuItem>
                            </>
                          ) : null}
                          <MenuItem onClick={() => showHistory(task)}>History</MenuItem>
                          <MenuSeparator />
                          <MenuItem variant="destructive" onClick={() => void remove(task)}>Delete</MenuItem>
                        </>
                      )}
                    />
                  );
                })}
                {ebayStatus ? (() => {
                  const view = ebayOffersRow(ebayStatus);
                  return (
                    <AutomationRow
                      view={view}
                      busy={busy === view.key}
                      onOpen={() => openPanel({ kind: "ebay_offers" })}
                      onToggle={setEbayOffers}
                      menu={(
                        <>
                          {ebayStatus.connected ? null : <MenuItem disabled={busy === view.key} onClick={connectEbay}>Connect eBay</MenuItem>}
                          <MenuItem onClick={() => openPanel({ kind: "ebay_offers" })}>Edit</MenuItem>
                          <MenuItem disabled={!view.on} onClick={() => setEbayOffers(false)}>Pause all</MenuItem>
                        </>
                      )}
                    />
                  );
                })() : null}
                {sharing.map((row) => {
                  const view = promotionRow(row);
                  return (
                    <AutomationRow
                      key={view.key}
                      view={view}
                      busy={busy === view.key}
                      onOpen={() => openPanel({ kind: "promotion", form: formFromAutomation(row) })}
                      onToggle={(on) => setPromotion(row, on)}
                      menu={(
                        <>
                          <MenuItem onClick={() => openPanel({ kind: "promotion", form: formFromAutomation(row) })}>Edit</MenuItem>
                          <MenuItem onClick={() => openPanel({ kind: "promotion_details", row })}>Listings and activity</MenuItem>
                          <MenuSeparator />
                          <MenuItem variant="destructive" onClick={() => void removePromotion(row)}>Delete</MenuItem>
                        </>
                      )}
                    />
                  );
                })}
              </ul>
            </ScrollableList>
          </Panel>
        )}
      </PageSection>

      <ScheduledDraftsSection onOpenListing={onOpenListing} />

      <AutoRelistSection onOpenListing={onOpenListing} />

      <OfferAnalytics />

      <Sheet open={panelOpen} onOpenChange={setPanelOpen}>
        <SheetPopup side="right" className="max-w-xl">
          {panel?.kind === "pick" ? (
            <PanelLayout title="New automation">
              <RowList>
                {kinds.map((item) => (
                  <ListRow
                    key={item.kind}
                    title={item.label}
                    meta={item.kind === "ebay_offers" && ebayStatus && !ebayStatus.connected ? "Connect eBay to send offers to watchers." : item.description}
                    valueHint={<ChevronRightIcon className="size-4" />}
                    onClick={() => pick(item.kind)}
                  />
                ))}
              </RowList>
            </PanelLayout>
          ) : panel?.kind === "edit" ? (
            <AutomationEditor
              key={panel.key}
              task={panel.task}
              onBack={panelBack}
              onSaved={() => {
                setPanelOpen(false);
                refresh();
              }}
            />
          ) : panel?.kind === "history" ? (
            <AutomationHistory key={panel.key} task={panel.task} runs={panel.runs} />
          ) : panel?.kind === "ebay_offers" ? (
            <PanelLayout title="eBay offers" onBack={panelBack}>
              <EbayOffersSettings />
            </PanelLayout>
          ) : panel?.kind === "promotion" ? (
            <PanelLayout
              title={`${panel.form.id ? "Edit" : "New"} ${
                panel.form.action === "share"
                  ? "sharing schedule"
                  : panel.form.action === "bundle_offer"
                    ? "private bundle offer"
                    : panel.form.action === "follow"
                      ? "follow rule"
                      : "offer rule"
              }`}
              onBack={panelBack}
            >
              <PromotionEditor
                key={panel.key}
                initial={panel.form}
                onSaved={() => {
                  setPanelOpen(false);
                  refresh();
                }}
                onCancel={() => setPanelOpen(false)}
              />
            </PanelLayout>
          ) : panel?.kind === "promotion_details" ? (
            <PanelLayout title={panel.row.name}>
              <PromotionDetails key={panel.key} automation={panel.row} />
            </PanelLayout>
          ) : null}
        </SheetPopup>
      </Sheet>
    </WorkspacePage>
  );
}

/** One automation of any kind: name and when, type, last and next run, a switch and a menu. */
function AutomationRow({ view, busy, onOpen, onToggle, menu }: {
  view: AutomationRowView;
  busy: boolean;
  onOpen: () => void;
  onToggle: (on: boolean) => void;
  menu: ReactNode;
}) {
  return (
    <li className="flex min-w-0 items-center gap-4 px-4 py-2.5 text-sm transition-colors hover:bg-accent/60">
      <button
        type="button"
        className="flex min-w-0 flex-1 cursor-pointer flex-col gap-0.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onClick={onOpen}
      >
        <span className="truncate font-medium text-foreground">{view.name}</span>
        {/* Up to two lines, never cut short without a way to read the rest. */}
        <span className="text-xs text-muted-foreground @2xl/page:line-clamp-2" title={view.when}>
          {view.type !== view.name ? <span className="@2xl/page:hidden">{view.type} · </span> : null}
          {view.when}
          <span className="@2xl/page:hidden">{view.on ? ` · next ${view.nextRun}` : ""}</span>
        </span>
        {view.detail ? <span className="text-xs text-muted-foreground @2xl/page:line-clamp-2" title={view.detail}>{view.detail}</span> : null}
        {view.note ? <span className="text-xs text-muted-foreground">{view.note}</span> : null}
      </button>
      <span className="hidden w-36 truncate text-xs text-muted-foreground @2xl/page:block">{view.type}</span>
      <span className="hidden w-28 text-xs text-muted-foreground tabular-nums @2xl/page:block">{view.lastRun}</span>
      <span className="hidden w-28 text-xs text-muted-foreground tabular-nums @2xl/page:block">{view.nextRun}</span>
      {/* The switch on every row; a locked one says why underneath. */}
      <span className="flex flex-col items-center gap-0.5 @2xl/page:w-24">
        <Switch
          size="sm"
          checked={view.on}
          disabled={busy || !view.toggleable}
          aria-label={view.on ? `Pause ${view.name}` : `Turn on ${view.name}`}
          onCheckedChange={onToggle}
        />
        {view.state ? <span className="text-2xs text-muted-foreground">{view.state}</span> : null}
      </span>
      <Menu>
        <MenuTrigger render={<Button variant="ghost" size="icon-xs" aria-label={`More for ${view.name}`} />}>
          <EllipsisIcon />
        </MenuTrigger>
        <MenuPopup align="end" width="content">{menu}</MenuPopup>
      </Menu>
    </li>
  );
}

function PanelLayout({ title, children, footer, onBack }: {
  title: string;
  children: ReactNode;
  footer?: ReactNode;
  /** Back to the type picker, when the seller came from it. */
  onBack?: () => void;
}) {
  return (
    <>
      <div className="flex h-14 shrink-0 items-center gap-1 px-5">
        {onBack ? (
          <Button variant="ghost" size="icon-xs" className="-ms-1.5" aria-label="Back to automation types" onClick={onBack}>
            <ChevronLeftIcon />
          </Button>
        ) : null}
        <SheetTitle className="text-base font-semibold">{title}</SheetTitle>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-5 pb-5">{children}</div>
      {footer ? (
        <div className="flex shrink-0 flex-wrap gap-2 border-t border-border/50 px-5 py-3 pb-[max(--spacing(3),env(safe-area-inset-bottom))]">
          {footer}
        </div>
      ) : null}
    </>
  );
}

/** New or edit: describe it in a sentence, or set it up by hand, preview, then save. */
function AutomationEditor({ task, onSaved, onBack }: { task: Automation | null; onSaved: () => void; onBack?: () => void }) {
  const [form, setForm] = useState<AutomationForm>(() => (task ? formFromTask(task) : emptyForm()));
  const [manual, setManual] = useState(task !== null);
  const [issues, setIssues] = useState<string[]>([]);
  const [preview, setPreview] = useState<AutomationPreview | null>(null);
  const [error, setError] = useState("");

  const patch = (next: Partial<AutomationForm>) => setForm((current) => ({ ...current, ...next }));

  const draft = useMutation({
    mutationFn: () => api.automations.draft(form.prompt, form.timezone),
    onSuccess: (result: AutomationDraft) => {
      setForm(formFromDraft(result));
      setIssues(result.issues || []);
      setPreview(null);
      setManual(true);
      setError("");
    },
    onError: (err: Error) => setError(err.message),
  });

  const showPreview = useMutation({
    mutationFn: () => api.automations.preview(bodyFromForm(form, false)),
    onSuccess: (result) => {
      setPreview(result);
      setIssues(result.issues || []);
      setError("");
    },
    onError: (err: Error) => setError(err.message),
  });

  const save = useMutation({
    mutationFn: (activate: boolean) => {
      const body = bodyFromForm(form, activate);
      return task ? api.automations.update(task.id, body) : api.automations.create(body);
    },
    onSuccess: onSaved,
    onError: (err: Error) => setError(err.message),
  });

  const included = preview?.items.filter((item) => item.include) ?? [];
  const skipped = preview?.items.filter((item) => !item.include) ?? [];

  return (
    <PanelLayout
      title={task ? "Edit automation" : "Price drop, relist or regenerate"}
      onBack={onBack}
      footer={(
        <>
          <Button size="sm" variant="outline" disabled={showPreview.isPending} onClick={() => showPreview.mutate()}>
            {showPreview.isPending ? "Checking…" : "Preview"}
          </Button>
          <Button size="sm" variant="outline" disabled={save.isPending} onClick={() => save.mutate(false)}>
            Save draft
          </Button>
          <Button size="sm" disabled={save.isPending} onClick={() => save.mutate(true)}>
            {save.isPending ? "Saving…" : "Save and confirm"}
          </Button>
        </>
      )}
    >
      <FormField label="Describe it">
        <Textarea
          value={form.prompt}
          placeholder="When an item reaches 60 days listed on eBay and Poshmark, delist and relist it and drop the price by 10%. Don't go below $15."
          onChange={(event) => patch({ prompt: event.target.value })}
        />
      </FormField>
      <div>
        <Button size="sm" variant="outline" disabled={!form.prompt.trim() || draft.isPending} onClick={() => draft.mutate()}>
          {draft.isPending ? "Reading…" : "Draft from prompt"}
        </Button>
      </div>

      <Collapsible open={manual} onOpenChange={setManual}>
        <CollapsibleTrigger
          render={<Button size="sm" variant="ghost" className="-ms-2 text-muted-foreground" />}
        >
          <ChevronDownIcon className={manual ? "rotate-180 transition-transform" : "transition-transform"} />
          Set it up manually
        </CollapsibleTrigger>
        <CollapsiblePanel>
          <div className="flex flex-col gap-4 pt-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <FormField label="Name">
                <Input nativeInput value={form.name} onChange={(event) => patch({ name: event.target.value })} />
              </FormField>
              <FormField label="Timezone">
                <Input nativeInput value={form.timezone} onChange={(event) => patch({ timezone: event.target.value })} />
              </FormField>
              <FormField label="When">
                <Choice
                  label="When"
                  value={form.kind}
                  options={[{ value: "once", label: "One time" }, { value: "daily", label: "Every day" }, { value: "weekly", label: "Every week" }]}
                  onChange={(kind) => patch({ kind, priceRepeat: kind === "once" ? "once" : "step" })}
                />
              </FormField>
              {form.kind === "once" ? (
                <FormField label="Date and time">
                  <Input nativeInput type="datetime-local" value={form.at} onChange={(event) => patch({ at: event.target.value })} />
                </FormField>
              ) : (
                <FormField label="Time">
                  <Input nativeInput type="time" value={form.time} onChange={(event) => patch({ time: event.target.value })} />
                </FormField>
              )}
            </div>
            {form.kind === "weekly" ? (
              <CheckGroup label="Days">
                {WEEKDAY_LABELS.map((label, index) => (
                  <Check
                    key={label}
                    label={label}
                    checked={form.weekdays.includes(index)}
                    onChange={(checked) => patch({
                      weekdays: checked ? [...form.weekdays, index].sort() : form.weekdays.filter((day) => day !== index),
                    })}
                  />
                ))}
              </CheckGroup>
            ) : null}
            <div className="grid gap-3 sm:grid-cols-2">
              <FormField label="Department">
                <Input nativeInput value={form.department} placeholder="Any" onChange={(event) => patch({ department: event.target.value })} />
              </FormField>
              <FormField label="Category">
                <Input nativeInput value={form.category} placeholder="Any" onChange={(event) => patch({ category: event.target.value })} />
              </FormField>
              <FormField label="Brand">
                <Input nativeInput value={form.brand} placeholder="Any" onChange={(event) => patch({ brand: event.target.value })} />
              </FormField>
              <FormField label="Listed at least (days)">
                <Input nativeInput inputMode="numeric" value={form.minAge} onChange={(event) => patch({ minAge: event.target.value })} />
              </FormField>
              <FormField label="Status">
                <Input nativeInput value={form.status} placeholder="Any" onChange={(event) => patch({ status: event.target.value })} />
              </FormField>
              <FormField label="Item ids">
                <Input nativeInput value={form.itemIds} placeholder="All matching items" onChange={(event) => patch({ itemIds: event.target.value })} />
              </FormField>
            </div>
            <CheckGroup label="Actions">
              <Check label="Regenerate" checked={form.regenerate} onChange={(regenerate) => patch({ regenerate })} />
              <Check label="Delist" checked={form.delist} onChange={(delist) => patch({ delist })} />
              <Check label="Relist" checked={form.relist} onChange={(relist) => patch({ relist })} />
              <Check label="Drop the price" checked={form.priceOn} onChange={(priceOn) => patch({ priceOn })} />
            </CheckGroup>
            {form.priceOn ? (
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField label="Drop by">
                  <Choice
                    label="Drop by"
                    value={form.priceMode}
                    options={[{ value: "percent", label: "Percent of the original price" }, { value: "amount", label: "Dollars off the original price" }]}
                    onChange={(priceMode) => patch({ priceMode })}
                  />
                </FormField>
                <FormField label={form.priceMode === "amount" ? "Amount ($)" : "Percent"}>
                  <Input nativeInput inputMode="decimal" value={form.priceValue} onChange={(event) => patch({ priceValue: event.target.value })} />
                </FormField>
                <FormField label="Floor ($)">
                  <Input nativeInput inputMode="decimal" value={form.floor} onChange={(event) => patch({ floor: event.target.value })} />
                </FormField>
                <FormField label="How often">
                  <Choice<AutomationForm["priceRepeat"]>
                    label="How often"
                    value={form.priceRepeat}
                    options={[{ value: "step", label: "Each cycle, off the original price" }, { value: "once", label: "One-time drop" }]}
                    onChange={(priceRepeat) => patch({ priceRepeat })}
                  />
                </FormField>
              </div>
            ) : null}
            <CheckGroup label="Marketplaces">
              {AUTOMATION_MARKETPLACES.map((name) => (
                <Check
                  key={name}
                  label={marketplaceName(name)}
                  checked={form.marketplaces.includes(name)}
                  onChange={(checked) => patch({
                    marketplaces: checked ? [...form.marketplaces, name] : form.marketplaces.filter((item) => item !== name),
                  })}
                />
              ))}
            </CheckGroup>
          </div>
        </CollapsiblePanel>
      </Collapsible>

      <PageNote>Scheduled changes save in Anteroom automatically. With marketplaces chosen, updates, listing, relisting and delisting wait for your approval for each item and marketplace. Without marketplaces, price and field changes stay local.</PageNote>

      {issues.length ? (
        <ul className="list-disc pl-5 text-sm text-muted-foreground">
          {issues.map((issue) => <li key={issue}>{issue}</li>)}
        </ul>
      ) : null}
      {error ? <FormError>{error}</FormError> : null}
      {preview ? (
        <div className="text-sm">
          <p className="mb-2">{preview.count} item{preview.count === 1 ? "" : "s"} would be touched. {preview.summary}</p>
          <ul className="flex flex-col gap-1">
            {included.map((item) => (
              <li key={item.conversation_id}>
                {item.title}
                {item.next_price != null ? ` · ${money(item.price)} → ${money(item.next_price)} from ${money(item.original_price)}` : ""}
                {item.age_days != null ? ` · ${item.age_days} ${item.age_days === 1 ? "day" : "days"} (${listedSourceLabel(item.listed_source)}${item.listed_at ? `, ${item.listed_at.slice(0, 10)}` : ""})` : ""}
                {item.marketplaces.length ? ` · ${item.marketplaces.map(marketplaceName).join(", ")}` : ""}
              </li>
            ))}
            {skipped.slice(0, 8).map((item) => (
              <li key={item.conversation_id} className="text-muted-foreground">
                {item.title}: {item.skip_reason}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </PanelLayout>
  );
}

/** Runs and what each did to each item. */
function AutomationHistory({ task, runs }: { task: Automation; runs: AutomationRun[] }) {
  return (
    <PanelLayout title={task.name}>
      {runs.length === 0 ? <EmptyRow>No runs yet.</EmptyRow> : null}
      <ul className="flex flex-col gap-3 text-sm">
        {runs.map((run) => (
          <li key={run.id}>
            <span className="text-xs text-muted-foreground">
              {formatRunTime(run.started_at || run.scheduled_for, task.timezone)} · {run.origin} · {run.status}{run.dry_run ? " · dry run" : ""}
              {run.error ? ` · ${run.error}` : ""}
            </span>
            <ul className="mt-1 flex flex-col gap-0.5">
              {run.items.map((item) => (
                <li key={item.conversation_id}>
                  {item.title || item.conversation_id}
                  {item.state ? ` — ${item.state}` : item.ok ? "" : ` — ${item.error || "failed"}`}
                  {item.down?.length ? ` · ${item.down.join(", ")}` : ""}
                  {item.next_price != null ? ` · ${money(item.price)} → ${money(item.next_price)}` : ""}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </PanelLayout>
  );
}
