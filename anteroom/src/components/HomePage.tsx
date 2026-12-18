import { useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlarmClockIcon,
  ArrowRightIcon,
  CheckCircle2Icon,
  CheckIcon,
  Columns2Icon,
  PencilIcon,
  PlusIcon,
  RefreshCwIcon,
  RotateCcwIcon,
  SlidersHorizontalIcon,
  TargetIcon,
  Trash2Icon,
  XIcon,
} from "lucide-react";
import { api } from "../api/client";
import { useChromeBridge } from "../app/chromeBridge";
import { useWorkspaceRuntime } from "../app/runtime";
import { dismissGettingStarted, useGettingStartedState } from "../onboarding";
import { GettingStartedCardView } from "./SetupChecklist";
import {
  ATTENTION_KINDS,
  applyAttentionInbox,
  applyGoalHomeSnapshot,
  browserTimeZone,
  parseDuplicatePairKey,
  patchHomeAfterDismiss,
  patchHomeAfterHiddenKinds,
  patchHomeAfterMerge,
  patchHomeAfterResolve,
  patchHomeAfterRestore,
  resolveLabel,
  type AttentionItem,
  type AttentionKind,
  type AttentionTarget,
  type GoalMetric,
  type GoalPeriod,
  type HomeSummaryResponse,
  type SellerGoalProgress,
} from "../api/home";
import { homeQuery } from "../api/pageQueries";
import { confirmDialog } from "../ui/confirmDialog";
import { profitGaps } from "./analyticsFormat";
import { Stat, StatGrid } from "./AnalyticsStat";
import { DuplicateCompareDialog } from "./DuplicateCompareDialog";
import { GoalPaceBadge, GoalPaceBar, hasPaceLine, paceSummary } from "./GoalPace";
import { WorkspaceTabs } from "./WorkspaceTabs";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import {
  Menu,
  MenuCheckboxItem,
  MenuGroup,
  MenuGroupLabel,
  MenuItem,
  MenuPopup,
  MenuSeparator,
  MenuTrigger,
} from "./ui/menu";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { Spinner } from "./ui/spinner";
import { toastManager } from "./ui/toast";
import {
  EmptyRow,
  FormError,
  FormField,
  PageError,
  PageSection,
  PageSkeleton,
  Panel,
  RowList,
  WorkspacePage,
} from "./WorkspacePage";

const PERIOD_OPTIONS: readonly { value: GoalPeriod; label: string }[] = [
  { value: "weekly", label: "Weekly" },
  { value: "monthly", label: "Monthly" },
  { value: "quarterly", label: "Quarterly" },
  { value: "yearly", label: "Yearly" },
];

const METRIC_OPTIONS: readonly { value: GoalMetric; label: string; placeholder: string }[] = [
  { value: "profit", label: "Profit ($)", placeholder: "2000" },
  { value: "sales", label: "Sales ($)", placeholder: "5000" },
  { value: "listings", label: "Listings created", placeholder: "100" },
  { value: "sell_through_rate", label: "Sell-through rate (%)", placeholder: "35" },
];

const ATTENTION_TABS = ["Active", "Snoozed", "Resolved"] as const;
type AttentionTab = (typeof ATTENTION_TABS)[number];

const KIND_LABELS: Record<AttentionKind, string> = {
  still_listed: "Still listed",
  expired_session: "Session",
  sale_check_stale: "Sales check",
  failed_job: "Publish error",
  unsent_edits: "Unsent edits",
  pending_approval: "Approval",
  relist_gap: "Relist gap",
  duplicate_listing: "Duplicate",
  return_review: "Return",
  scheduled_waiting: "Waiting",
  poshmark_listing_inactive: "Poshmark stale",
  poshmark_sharing_paused: "Sharing paused",
};

const KIND_MENU_LABELS: Record<AttentionKind, string> = {
  still_listed: "Sold item still listed",
  expired_session: "Expired sessions",
  sale_check_stale: "Stale sales checks",
  failed_job: "Publish errors",
  unsent_edits: "Unsent edits",
  pending_approval: "Approvals",
  relist_gap: "Relist gaps",
  duplicate_listing: "Duplicates",
  return_review: "Returns",
  scheduled_waiting: "Scheduled waiting on Chrome",
  poshmark_listing_inactive: "Poshmark listings approaching the 60-day limit",
  poshmark_sharing_paused: "Poshmark sharing paused",
};

function formatCurrency(value: number | null): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const sign = value < 0 ? "-" : "";
  const abs = Math.abs(value);
  return `${sign}$${abs.toLocaleString(undefined, { minimumFractionDigits: abs % 1 === 0 ? 0 : 2, maximumFractionDigits: 2 })}`;
}

function formatGoalValue(value: number, unit: SellerGoalProgress["unit"]): string {
  if (unit === "currency") return formatCurrency(value);
  if (unit === "percent") return `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })}%`;
  return value.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatWindow(start: string, end: string): string {
  const fmt = (iso: string) => {
    const parsed = new Date(`${iso}T12:00:00Z`);
    if (Number.isNaN(parsed.getTime())) return iso;
    return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
  };
  return `${fmt(start)} – ${fmt(end)}`;
}

function formatHeaderDate(isoDate: string): string {
  const parsed = new Date(`${isoDate}T12:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return isoDate;
  return parsed.toLocaleDateString(undefined, {
    weekday: "long",
    month: "long",
    day: "numeric",
    timeZone: "UTC",
  });
}

function formatRelativeTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function priorityBadgeVariant(priority: AttentionItem["priority"]): "error" | "warning" | "outline" {
  if (priority === "high") return "error";
  if (priority === "medium") return "warning";
  return "outline";
}

export interface HomeOnboardingProps {
  providerConfigured: boolean;
  extensionConnected: boolean;
  inventoryCount?: number;
  creating?: boolean;
  onOpenProviders: () => void;
  onOpenConnections: (targetId?: string) => void;
  onCreateListing: () => void;
  onImportListings: () => void;
  onStartGuide?: () => void;
}

export interface HomePageProps {
  onNavigateAttention: (target: AttentionTarget) => void;
  onboarding?: HomeOnboardingProps;
}

export function HomePage({ onNavigateAttention, onboarding }: HomePageProps) {
  const runtime = useWorkspaceRuntime();
  const bridge = useChromeBridge();
  const { dismissed: checklistDismissed, reopened: checklistReopened } = useGettingStartedState();
  const checkOnboarding = Boolean(onboarding) && (!checklistDismissed || checklistReopened);
  const directConnections = useQuery({
    queryKey: ["direct-connections"],
    queryFn: api.directConnections.status,
    staleTime: 30_000,
    retry: false,
    enabled: checkOnboarding,
  });
  const sessionsEnabled = checkOnboarding && (
    runtime.hosted
      ? runtime.features.has("marketplace_sessions")
      : Boolean(onboarding?.extensionConnected)
  );
  const marketplaceSessions = useQuery({
    queryKey: ["marketplace-sessions"],
    queryFn: api.marketplaceSessions.status,
    staleTime: 60_000,
    retry: false,
    enabled: sessionsEnabled,
  });
  const timezone = useMemo(() => browserTimeZone(), []);
  const queryClient = useQueryClient();
  const queryDef = useMemo(() => homeQuery(timezone), [timezone]);

  const { data, isPending, isFetching, error, refetch } = useQuery<HomeSummaryResponse>(queryDef);

  const [attentionTab, setAttentionTab] = useState<AttentionTab>("Active");
  const [comparingDuplicate, setComparingDuplicate] = useState<AttentionItem | null>(null);
  const [goalFormOpen, setGoalFormOpen] = useState(false);
  const goalFormVersion = useRef(0);
  const [editingGoalId, setEditingGoalId] = useState<string | null>(null);
  const [goalPeriod, setGoalPeriod] = useState<GoalPeriod>("monthly");
  const [goalMetric, setGoalMetric] = useState<GoalMetric>("profit");
  const [goalTarget, setGoalTarget] = useState("");
  const [goalLabel, setGoalLabel] = useState("");
  const [goalTargetError, setGoalTargetError] = useState<string | null>(null);
  const [goalFormError, setGoalFormError] = useState<string | null>(null);

  const syncGoalsHome = async (next: HomeSummaryResponse | null | undefined) => {
    await queryClient.cancelQueries({ queryKey: queryDef.queryKey, exact: true });
    if (next) {
      const local = queryClient.getQueryData<HomeSummaryResponse>(queryDef.queryKey);
      queryClient.setQueryData(queryDef.queryKey, applyGoalHomeSnapshot(next, local));
    } else {
      await queryClient.invalidateQueries({ queryKey: queryDef.queryKey, exact: true });
    }
  };

  const patchHomeCache = (patch: (current: HomeSummaryResponse) => HomeSummaryResponse) => {
    const current = queryClient.getQueryData<HomeSummaryResponse>(queryDef.queryKey);
    if (!current) return undefined;
    const next = patch(current);
    queryClient.setQueryData(queryDef.queryKey, next);
    return current;
  };

  // Goals share one queue so overlapping edits stay ordered. Dismiss/restore
  // stay off that queue and patch the cache immediately — a full Today rebuild
  // used to stall every Dismiss on large inventories. Same-alert dismiss then
  // restore still runs in order so a late dismiss cannot undo a newer restore.
  // Goal responses only refresh today/goals so they cannot wipe those patches.
  const goalMutationScope = { id: "today-goals" };
  const attentionQueues = useRef(new Map<string, Promise<unknown>>());
  const attentionEpoch = useRef(new Map<string, number>());
  const inboxMutationVersion = useRef(0);

  const bumpAttentionEpoch = (key: string) => {
    inboxMutationVersion.current++;
    const next = (attentionEpoch.current.get(key) ?? 0) + 1;
    attentionEpoch.current.set(key, next);
    return next;
  };

  const runAttentionOp = <T,>(key: string, op: () => Promise<T>): Promise<T> => {
    const prior = attentionQueues.current.get(key) ?? Promise.resolve();
    const next = prior.catch(() => undefined).then(op);
    attentionQueues.current.set(key, next.then(() => undefined, () => undefined));
    return next;
  };

  const attentionOpIsCurrent = (key: string, epoch: number | undefined) =>
    epoch != null && attentionEpoch.current.get(key) === epoch;

  const saveGoal = useMutation({
    scope: goalMutationScope,
    mutationFn: ({ id, body }: {
      id: string | null;
      body: Parameters<typeof api.home.upsertGoal>[0];
      formVersion: number;
    }) => id ? api.home.updateGoal(id, body, timezone) : api.home.upsertGoal(body, timezone),
    onSuccess: async (res, { formVersion }) => {
      await syncGoalsHome(res.home);
      if (goalFormVersion.current !== formVersion) return;
      setGoalFormOpen(false);
      setEditingGoalId(null);
      setGoalTarget("");
      setGoalLabel("");
      setGoalTargetError(null);
      setGoalFormError(null);
    },
    onError: (err, { formVersion }) => {
      if (goalFormVersion.current !== formVersion) return;
      setGoalFormError(err instanceof Error ? err.message : "Could not save goal.");
    },
  });

  const removeGoal = useMutation({
    scope: goalMutationScope,
    mutationFn: (goalId: string) => api.home.deleteGoal(goalId, timezone),
    onSuccess: (res) => syncGoalsHome(res.home),
    onError: () => { toastManager.add({ type: "error", title: "Could not delete goal" }); },
  });

  const dismissItem = useMutation({
    mutationFn: (item: AttentionItem) =>
      runAttentionOp(item.key, () => api.home.dismissAttention(item.key, item.kind, timezone)),
    onMutate: async (item) => {
      await queryClient.cancelQueries({ queryKey: queryDef.queryKey, exact: true });
      const epoch = bumpAttentionEpoch(item.key);
      patchHomeCache((current) => patchHomeAfterDismiss(current, item));
      return { key: item.key, epoch };
    },
    onSuccess: (res, item, ctx) => {
      if (!attentionOpIsCurrent(item.key, ctx?.epoch)) return;
      patchHomeCache((current) => patchHomeAfterDismiss(current, item, res.dismissal));
    },
    onError: async (_err, item, ctx) => {
      if (!attentionOpIsCurrent(item.key, ctx?.epoch)) return;
      toastManager.add({ type: "error", title: "Could not snooze alert" });
      await queryClient.invalidateQueries({ queryKey: queryDef.queryKey, exact: true });
    },
  });

  const resolveItem = useMutation({
    mutationFn: (item: AttentionItem) =>
      runAttentionOp(item.key, () => api.home.resolveAttention(item)),
    onMutate: async (item) => {
      await queryClient.cancelQueries({ queryKey: queryDef.queryKey, exact: true });
      const epoch = bumpAttentionEpoch(item.key);
      patchHomeCache((current) => patchHomeAfterResolve(current, item));
      return { key: item.key, epoch };
    },
    onSuccess: (res, item, ctx) => {
      if (!attentionOpIsCurrent(item.key, ctx?.epoch)) return;
      patchHomeCache((current) => patchHomeAfterResolve(current, item, res.resolution));
    },
    onError: async (_err, item, ctx) => {
      if (!attentionOpIsCurrent(item.key, ctx?.epoch)) return;
      toastManager.add({ type: "error", title: "Could not resolve alert" });
      await queryClient.invalidateQueries({ queryKey: queryDef.queryKey, exact: true });
    },
  });

  const restoreItem = useMutation({
    mutationFn: (itemKey: string) =>
      runAttentionOp(itemKey, () => api.home.restoreAttention(itemKey, timezone)),
    onMutate: async (itemKey) => {
      await queryClient.cancelQueries({ queryKey: queryDef.queryKey, exact: true });
      const epoch = bumpAttentionEpoch(itemKey);
      patchHomeCache((current) => patchHomeAfterRestore(current, itemKey));
      return { key: itemKey, epoch };
    },
    onSuccess: (res, itemKey, ctx) => {
      if (!attentionOpIsCurrent(itemKey, ctx?.epoch)) return;
      patchHomeCache((current) => patchHomeAfterRestore(current, res.item_key ?? itemKey));
    },
    onError: async (_err, itemKey, ctx) => {
      if (!attentionOpIsCurrent(itemKey, ctx?.epoch)) return;
      toastManager.add({ type: "error", title: "Could not restore alert" });
      await queryClient.invalidateQueries({ queryKey: queryDef.queryKey, exact: true });
    },
  });

  const PREFS_OP_KEY = "__preferences__";
  const updateAttentionPreferences = useMutation({
    mutationFn: (hiddenKinds: AttentionKind[]) =>
      runAttentionOp(PREFS_OP_KEY, () => api.home.setAttentionPreferences(hiddenKinds)),
    onMutate: async (hiddenKinds) => {
      await queryClient.cancelQueries({ queryKey: queryDef.queryKey, exact: true });
      const epoch = bumpAttentionEpoch(PREFS_OP_KEY);
      const inboxVersion = inboxMutationVersion.current;
      patchHomeCache((current) => patchHomeAfterHiddenKinds(current, hiddenKinds));
      return { epoch, inboxVersion };
    },
    onSuccess: (res, _hiddenKinds, ctx) => {
      if (!attentionOpIsCurrent(PREFS_OP_KEY, ctx?.epoch)) return;
      if (inboxMutationVersion.current !== ctx?.inboxVersion) {
        void queryClient.invalidateQueries({ queryKey: queryDef.queryKey, exact: true });
        return;
      }
      patchHomeCache((current) => applyAttentionInbox(current, res.inbox));
    },
    onError: async (_err, _hiddenKinds, ctx) => {
      if (!attentionOpIsCurrent(PREFS_OP_KEY, ctx?.epoch)) return;
      toastManager.add({ type: "error", title: "Could not save Needs attention categories" });
      await queryClient.invalidateQueries({ queryKey: queryDef.queryKey, exact: true });
    },
  });

  const isComparableDuplicate = (item: AttentionItem) =>
    item.kind === "duplicate_listing" && parseDuplicatePairKey(item.key) !== null;

  const handleAttentionAction = (item: AttentionItem) => {
    if (isComparableDuplicate(item)) {
      setComparingDuplicate(item);
      return;
    }
    onNavigateAttention(item.target);
  };

  const openNewGoalForm = () => {
    goalFormVersion.current++;
    setEditingGoalId(null);
    setGoalPeriod("monthly");
    setGoalMetric("profit");
    setGoalTarget("");
    setGoalLabel("");
    setGoalTargetError(null);
    setGoalFormError(null);
    setGoalFormOpen(true);
  };

  const openEditGoalForm = (goal: SellerGoalProgress) => {
    goalFormVersion.current++;
    setEditingGoalId(goal.id);
    setGoalPeriod(goal.period);
    setGoalMetric(goal.metric);
    setGoalTarget(String(goal.target));
    setGoalLabel(goal.custom_label ?? "");
    setGoalTargetError(null);
    setGoalFormError(null);
    setGoalFormOpen(true);
  };

  const cancelGoalForm = () => {
    goalFormVersion.current++;
    setGoalFormOpen(false);
    setEditingGoalId(null);
    setGoalTargetError(null);
    setGoalFormError(null);
  };

  const handleGoalSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (saveGoal.isPending) return;
    const trimmedTarget = goalTarget.trim();
    const target = Number(trimmedTarget);
    if (!trimmedTarget || !Number.isFinite(target) || target <= 0) {
      setGoalTargetError("Enter a target greater than zero.");
      setGoalFormError(null);
      return;
    }
    if (goalMetric === "sell_through_rate" && target > 100) {
      setGoalTargetError("Sell-through rate target cannot exceed 100%.");
      setGoalFormError(null);
      return;
    }
    setGoalTargetError(null);
    setGoalFormError(null);
    saveGoal.mutate({
      id: editingGoalId,
      body: { period: goalPeriod, metric: goalMetric, target, label: goalLabel.trim() || null },
      formVersion: goalFormVersion.current,
    });
  };

  const metricOption = METRIC_OPTIONS.find((opt) => opt.value === goalMetric) ?? METRIC_OPTIONS[0]!;
  const periodOption = PERIOD_OPTIONS.find((opt) => opt.value === goalPeriod) ?? PERIOD_OPTIONS[1]!;

  if (isPending && !data) {
    return (
      <WorkspacePage>
        <h1 className="sr-only">Today</h1>
        <PageSkeleton label="Loading Today…" />
      </WorkspacePage>
    );
  }

  if (error && !data) {
    return (
      <WorkspacePage>
        <h1 className="sr-only">Today</h1>
        <PageError message={error.message} />
      </WorkspacePage>
    );
  }

  const today = data?.today;
  const goals = data?.goals ?? [];
  const activeAttention = data?.needs_attention ?? [];
  const dismissedAttention = data?.dismissed ?? [];
  const resolvedAttention = data?.resolved ?? [];
  const hiddenKinds = data?.hidden_kinds ?? [];
  const hiddenKindSet = new Set<AttentionKind>(hiddenKinds);
  const toggleAttentionKind = (kind: AttentionKind) => {
    const nextHidden = hiddenKindSet.has(kind)
      ? hiddenKinds.filter((entry) => entry !== kind)
      : [...hiddenKinds, kind];
    updateAttentionPreferences.mutate(nextHidden);
  };

  const profitHint = (() => {
    if (!today || today.units_sold === 0) return "Recorded profit today";
    if (today.profit == null) return "Record sale prices and costs to see profit";
    const gaps = profitGaps({
      count: today.units_sold,
      revenue_known: today.units_sold,
      profit_known: today.profit_known,
      fees_known: today.fees_known ?? today.profit_known,
      shipping_known: today.shipping_known ?? today.profit_known,
    });
    return gaps ? `Partial: ${gaps}` : "After fees, shipping and cost";
  })();

  const automationHint = today
    ? `${today.shares_sent.toLocaleString()} ${today.shares_sent === 1 ? "share" : "shares"} · ${today.offers_sent.toLocaleString()} ${today.offers_sent === 1 ? "offer" : "offers"}`
    : undefined;

  const managedAI = runtime.features.has("managed_ai");
  const ebayConnected = Boolean(directConnections.data?.accounts?.ebay?.connected);
  const etsyConnected = Boolean(directConnections.data?.accounts?.etsy?.connected);
  const bridgeConnected = runtime.hosted ? Boolean(bridge?.connected) : Boolean(onboarding?.extensionConnected);
  const chromeMarketplaceConnected = Object.values(marketplaceSessions.data?.sessions ?? {}).some(
    (session) => session?.state === "signed_in" || session?.cloud_connected,
  );
  const inventoryCount = onboarding?.inventoryCount;
  const aiReady = managedAI || Boolean(onboarding?.providerConfigured);
  const onboardingLoading = inventoryCount === undefined
    || directConnections.isPending
    || (sessionsEnabled && marketplaceSessions.isPending);
  const hasInventory = (inventoryCount ?? 0) > 0;
  // Treat sellers who already have AI ready and existing inventory as onboarded
  // unless they explicitly reopen the checklist, so Chrome-only sellers are not
  // nudged whenever Chrome happens to be closed or when opening on a phone.
  const setupComplete = aiReady && hasInventory;
  const showGettingStarted = Boolean(onboarding)
    && !checklistDismissed
    && (checklistReopened || (!onboardingLoading && !setupComplete));

  return (
    <WorkspacePage>
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="sr-only">Today</h1>
        {today ? <p className="text-sm text-muted-foreground">{formatHeaderDate(today.date)}</p> : null}
        <Button type="button" variant="outline" size="sm" onClick={() => void refetch()} disabled={isFetching}>
          {isFetching ? <Spinner /> : <RefreshCwIcon />}
          Refresh
        </Button>
      </header>

      {error ? <PageError message={error.message} /> : null}

      {showGettingStarted && onboarding ? (
        <GettingStartedCardView
          hosted={runtime.hosted}
          managedAI={managedAI}
          providerConfigured={onboarding.providerConfigured}
          ebayConnected={ebayConnected}
          etsyConnected={etsyConnected}
          bridgeConnected={bridgeConnected}
          chromeMarketplaceConnected={chromeMarketplaceConnected}
          inventoryCount={inventoryCount ?? 0}
          creating={onboarding.creating}
          onOpenProviders={onboarding.onOpenProviders}
          onOpenConnections={onboarding.onOpenConnections}
          onCreateListing={onboarding.onCreateListing}
          onImportListings={onboarding.onImportListings}
          onStartGuide={onboarding.onStartGuide}
          onDismiss={dismissGettingStarted}
        />
      ) : null}

      <PageSection
        title={
          <span className="flex items-center gap-2">
            <span>Needs attention</span>
            {activeAttention.length > 0 ? (
              <Badge variant="secondary" size="sm">
                {activeAttention.length}
              </Badge>
            ) : null}
          </span>
        }
        actions={
          <Menu>
            <MenuTrigger
              render={
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  aria-label="Choose Needs attention categories"
                />
              }
            >
              <SlidersHorizontalIcon />
              <span className="tabular-nums">
                {hiddenKinds.length > 0
                  ? `Categories (${ATTENTION_KINDS.length - hiddenKinds.length}/${ATTENTION_KINDS.length})`
                  : "Categories"}
              </span>
            </MenuTrigger>
            <MenuPopup align="end" width="content">
              <MenuGroup>
                <MenuGroupLabel>Show in Needs attention</MenuGroupLabel>
                {ATTENTION_KINDS.map((kind) => (
                  <MenuCheckboxItem
                    key={kind}
                    variant="switch"
                    checked={!hiddenKindSet.has(kind)}
                    closeOnClick={false}
                    onCheckedChange={() => toggleAttentionKind(kind)}
                  >
                    {KIND_MENU_LABELS[kind]}
                  </MenuCheckboxItem>
                ))}
              </MenuGroup>
              {hiddenKinds.length > 0 ? (
                <>
                  <MenuSeparator />
                  <MenuItem onClick={() => updateAttentionPreferences.mutate([])}>
                    Show all categories
                  </MenuItem>
                </>
              ) : null}
            </MenuPopup>
          </Menu>
        }
      >
        <WorkspaceTabs
          label="Needs attention views"
          items={ATTENTION_TABS}
          value={attentionTab}
          onChange={(next) => setAttentionTab(next as AttentionTab)}
        >
          {attentionTab === "Active" ? (
            activeAttention.length === 0 ? (
              <EmptyRow>
                <span className="inline-flex flex-wrap items-center gap-1.5">
                  <CheckCircle2Icon className="size-3.5 text-success" />
                  {hiddenKinds.length > 0 ? (
                    <>
                      <span>
                        All caught up. {hiddenKinds.length}{" "}
                        {hiddenKinds.length === 1 ? "category is" : "categories are"} hidden.
                      </span>
                      <Button
                        type="button"
                        variant="link"
                        size="xs"
                        className="h-auto p-0 text-xs"
                        onClick={() => updateAttentionPreferences.mutate([])}
                      >
                        Show all
                      </Button>
                    </>
                  ) : (
                    <span>All caught up. Nothing needs attention right now.</span>
                  )}
                </span>
              </EmptyRow>
            ) : (
              <RowList>
                {activeAttention.map((item) => (
                  <li key={item.key} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-sm">
                    <div className="flex min-w-0 flex-1 flex-col gap-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={priorityBadgeVariant(item.priority)} size="sm">
                          {KIND_LABELS[item.kind]}
                        </Badge>
                        <span className="truncate font-medium text-foreground">{item.title}</span>
                        {formatRelativeTime(item.occurred_at) ? (
                          <span className="text-xs text-muted-foreground tabular-nums">
                            {formatRelativeTime(item.occurred_at)}
                          </span>
                        ) : null}
                      </div>
                      <p className="text-xs text-muted-foreground">{item.detail}</p>
                    </div>
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={() => handleAttentionAction(item)}
                      >
                        {isComparableDuplicate(item) ? <Columns2Icon /> : null}
                        {item.action_label}
                        {isComparableDuplicate(item) ? null : <ArrowRightIcon />}
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        onClick={() => resolveItem.mutate(item)}
                        aria-label={`${resolveLabel(item.kind)}: ${item.title}`}
                        title={item.kind === "duplicate_listing"
                          ? "Never flag this pair again"
                          : "Hide until something changes"}
                      >
                        <CheckIcon />
                        {resolveLabel(item.kind)}
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        onClick={() => dismissItem.mutate(item)}
                        aria-label={`Snooze 7 days: ${item.title}`}
                        title="Hide for 7 days"
                      >
                        <AlarmClockIcon />
                        Snooze 7 days
                      </Button>
                    </div>
                  </li>
                ))}
              </RowList>
            )
          ) : attentionTab === "Resolved" ? (
            resolvedAttention.length === 0 ? (
              <EmptyRow>
                No resolved items. A resolved alert stays here until its situation changes, like another sale or a new error. Pairs marked not duplicates stay here for good.
              </EmptyRow>
            ) : (
              <RowList>
                {resolvedAttention.map((item) => (
                  <li key={item.key} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-sm">
                    <div className="flex min-w-0 flex-1 flex-col gap-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant="outline" size="sm">
                          {KIND_LABELS[item.kind]}
                        </Badge>
                        <span className="truncate font-medium text-foreground">{item.title}</span>
                        {formatRelativeTime(item.resolved_at) ? (
                          <span className="text-xs text-muted-foreground tabular-nums">
                            {item.kind === "duplicate_listing" ? "Not duplicates" : "Resolved"} {formatRelativeTime(item.resolved_at)}
                          </span>
                        ) : null}
                      </div>
                      <p className="text-xs text-muted-foreground">{item.detail}</p>
                    </div>
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        onClick={() => restoreItem.mutate(item.key)}
                        aria-label={`Restore ${item.title}`}
                      >
                        <RotateCcwIcon />
                        Restore
                      </Button>
                    </div>
                  </li>
                ))}
              </RowList>
            )
          ) : dismissedAttention.length === 0 ? (
            <EmptyRow>
              No snoozed items. Snoozed alerts stay here for 7 days, then come back if they still apply.
            </EmptyRow>
          ) : (
            <RowList>
              {dismissedAttention.map((item) => (
                <li key={item.key} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-sm">
                  <div className="flex min-w-0 flex-1 flex-col gap-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="outline" size="sm">
                        {KIND_LABELS[item.kind]}
                      </Badge>
                      <span className="truncate font-medium text-foreground">{item.title}</span>
                      {item.reappears_in_days != null ? (
                        <span className="text-xs text-muted-foreground tabular-nums">
                          Reappears in {item.reappears_in_days} {item.reappears_in_days === 1 ? "day" : "days"}
                        </span>
                      ) : null}
                    </div>
                    <p className="text-xs text-muted-foreground">{item.detail}</p>
                  </div>
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => handleAttentionAction(item)}
                    >
                      {isComparableDuplicate(item) ? <Columns2Icon /> : null}
                      {item.action_label}
                      {isComparableDuplicate(item) ? null : <ArrowRightIcon />}
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      onClick={() => restoreItem.mutate(item.key)}
                      aria-label={`Restore ${item.title}`}
                    >
                      <RotateCcwIcon />
                      Restore
                    </Button>
                  </div>
                </li>
              ))}
            </RowList>
          )}
        </WorkspaceTabs>
      </PageSection>

      <PageSection title="Today's summary">
        <StatGrid className="grid-cols-2 @3xl/page:grid-cols-5">
          <Stat
            label="Units listed"
            value={String(today?.units_listed ?? 0)}
            hint={
              today && today.drafts_created > 0
                ? `${today.drafts_created} ${today.drafts_created === 1 ? "draft" : "drafts"} created today`
                : "New listings today"
            }
          />
          <Stat
            label="Units sold"
            value={String(today?.units_sold ?? 0)}
            hint="Paid orders today"
          />
          <Stat
            label="Revenue"
            value={formatCurrency(today?.revenue ?? 0)}
            hint="Gross sales today"
          />
          <Stat
            label="Profit"
            value={today?.profit == null ? "—" : formatCurrency(today.profit)}
            negative={typeof today?.profit === "number" && today.profit < 0}
            hint={profitHint}
          />
          <Stat
            label="Automations"
            value={String(today?.automation_actions ?? 0)}
            hint={automationHint}
          />
        </StatGrid>
      </PageSection>

      <PageSection
        title="Goals"
        description="Track weekly, monthly, quarterly, or yearly profit, sales, listing volume, or sell-through rate."
        actions={
          <Button type="button" variant="outline" size="sm" aria-expanded={goalFormOpen} onClick={openNewGoalForm}>
            <PlusIcon />
            Add goal
          </Button>
        }
      >
        {goalFormOpen ? (
          <Panel divided={false} className="p-4">
            <form onSubmit={handleGoalSubmit} noValidate className="flex flex-col gap-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-medium text-foreground">
                  {editingGoalId ? "Edit goal" : "New goal"}
                </span>
                <Button type="button" variant="ghost" size="xs" onClick={cancelGoalForm} aria-label="Close goal form">
                  <XIcon />
                </Button>
              </div>
              <div className="grid grid-cols-1 gap-3 @xl/page:grid-cols-4">
                <FormField label="Period">
                  <Select value={goalPeriod} onValueChange={(v) => setGoalPeriod((v as GoalPeriod) ?? "monthly")}>
                    <SelectTrigger size="sm" aria-label="Goal period">
                      <SelectValue>{periodOption.label}</SelectValue>
                    </SelectTrigger>
                    <SelectPopup>
                      {PERIOD_OPTIONS.map((opt) => (
                        <SelectItem key={opt.value} value={opt.value}>
                          {opt.label}
                        </SelectItem>
                      ))}
                    </SelectPopup>
                  </Select>
                </FormField>
                <FormField label="Metric">
                  <Select
                    value={goalMetric}
                    onValueChange={(v) => {
                      setGoalMetric((v as GoalMetric) ?? "profit");
                      setGoalTargetError(null);
                    }}
                  >
                    <SelectTrigger size="sm" aria-label="Goal metric">
                      <SelectValue>{metricOption.label}</SelectValue>
                    </SelectTrigger>
                    <SelectPopup>
                      {METRIC_OPTIONS.map((opt) => (
                        <SelectItem key={opt.value} value={opt.value}>
                          {opt.label}
                        </SelectItem>
                      ))}
                    </SelectPopup>
                  </Select>
                </FormField>
                <FormField label="Target">
                  <Input
                    type="number"
                    step="any"
                    min="0.01"
                    max={goalMetric === "sell_through_rate" ? "100" : undefined}
                    value={goalTarget}
                    onChange={(event) => {
                      setGoalTarget(event.target.value);
                      if (goalTargetError) setGoalTargetError(null);
                    }}
                    placeholder={metricOption.placeholder}
                    aria-label="Goal target"
                    aria-invalid={goalTargetError ? true : undefined}
                    aria-describedby={goalTargetError ? "goal-target-error" : undefined}
                    required
                  />
                  {goalTargetError ? <FormError id="goal-target-error">{goalTargetError}</FormError> : null}
                </FormField>
                <FormField label="Label (optional)">
                  <Input
                    type="text"
                    value={goalLabel}
                    onChange={(event) => setGoalLabel(event.target.value)}
                    placeholder={`${periodOption.label} target`}
                    aria-label="Goal label"
                    maxLength={80}
                  />
                </FormField>
              </div>
              {goalFormError ? <FormError>{goalFormError}</FormError> : null}
              <div className="flex items-center justify-end gap-2">
                <Button type="button" variant="ghost" size="sm" onClick={cancelGoalForm}>
                  Cancel
                </Button>
                <Button type="submit" size="sm" disabled={saveGoal.isPending}>
                  {saveGoal.isPending ? <Spinner /> : <TargetIcon />}
                  {editingGoalId ? "Save changes" : "Save goal"}
                </Button>
              </div>
            </form>
          </Panel>
        ) : null}

        {goals.length === 0 ? (
          <EmptyRow>
            No goals set yet. Use Add goal to set a target.
          </EmptyRow>
        ) : (
          <div className="grid grid-cols-1 gap-3 @2xl/page:grid-cols-2">
            {goals.map((goal) => {
              const remainingText =
                goal.remaining <= 0
                  ? "Target reached"
                  : `${formatGoalValue(goal.remaining, goal.unit)} remaining`;
              return (
                <Panel key={goal.id} divided={false} className="flex flex-col gap-3 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex min-w-0 flex-col gap-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="truncate text-sm font-medium text-foreground">{goal.label}</span>
                        <GoalPaceBadge goal={goal} format={formatGoalValue} />
                      </div>
                      <span className="text-xs text-muted-foreground tabular-nums">
                        {formatWindow(goal.window_start, goal.window_end)} · {goal.days_remaining}{" "}
                        {goal.days_remaining === 1 ? "day" : "days"} left
                      </span>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        onClick={() => openEditGoalForm(goal)}
                        aria-label={`Edit ${goal.label}`}
                      >
                        <PencilIcon />
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        disabled={removeGoal.isPending}
                        onClick={async () => {
                          if (await confirmDialog(`Delete “${goal.label}”?`, { variant: "destructive", confirmLabel: "Delete goal" })) {
                            removeGoal.mutate(goal.id);
                          }
                        }}
                        aria-label={`Delete ${goal.label}`}
                      >
                        <Trash2Icon />
                      </Button>
                    </div>
                  </div>

                  <div className="flex items-baseline justify-between gap-2 tabular-nums">
                    <div className="flex items-baseline gap-1.5">
                      <span className="text-xl font-semibold tracking-tight text-foreground">
                        {formatGoalValue(goal.current, goal.unit)}
                      </span>
                      <span className="text-xs text-muted-foreground">
                        / {formatGoalValue(goal.target, goal.unit)}
                      </span>
                    </div>
                    <span className="text-xs text-muted-foreground">{remainingText}</span>
                  </div>

                  <div className="flex flex-col gap-1.5">
                    <GoalPaceBar goal={goal} />
                    <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground tabular-nums">
                      <span>{paceSummary(goal)}</span>
                      {hasPaceLine(goal) ? null : (
                        <span>{goal.note ?? `Window ${goal.days_elapsed}/${goal.days_total}d`}</span>
                      )}
                    </div>
                  </div>
                </Panel>
              );
            })}
          </div>
        )}
      </PageSection>

      <DuplicateCompareDialog
        item={comparingDuplicate}
        onOpenChange={(open) => {
          if (!open) setComparingDuplicate(null);
        }}
        onOpenListing={(conversationId) => {
          setComparingDuplicate(null);
          onNavigateAttention({ view: "listings", conversation_id: conversationId });
        }}
        onMarkNotDuplicates={(item) => {
          setComparingDuplicate(null);
          resolveItem.mutate(item);
        }}
        onMerged={async (item, { keptId, mergedId }) => {
          setComparingDuplicate(null);
          await queryClient.cancelQueries({ queryKey: queryDef.queryKey, exact: true });
          bumpAttentionEpoch(item.key);
          patchHomeCache((current) => patchHomeAfterMerge(current, item.key, mergedId));
          for (const key of [
            ["home"],
            ["similar-items"],
            ["conversations"],
            ["analytics"],
            ["sales-ledger"],
            ["conversation", keptId],
            ["listing", keptId],
            ["marketplace-listings", keptId],
            ["conversation", mergedId],
            ["listing", mergedId],
            ["marketplace-listings", mergedId],
          ]) {
            void queryClient.invalidateQueries({ queryKey: key });
          }
          toastManager.add({ type: "success", title: "Listings merged" });
        }}
      />
    </WorkspacePage>
  );
}
