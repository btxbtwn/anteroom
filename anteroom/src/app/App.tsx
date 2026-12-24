import { useWorkspaceRuntime } from "./runtime";
import { useMobileLayout } from "../lib/useMobileLayout";
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useReducer, type CSSProperties } from "react";
import { bulkOriginToDiscard, discardBlankDraft, discardBlankDraftOnExit } from "./blankDraft";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { refreshInventory, refreshInventoryNow } from "../api/inventoryRefresh";
import { BUSY_POLL_MS, IDLE_POLL_MS, hasOpenJob, inventoryPollMs, pollMs } from "../api/polling";
import { useReloadStaleFrontend } from "../components/BuildVersion";
import { AntAvatar } from "../components/AntAvatar";
import { ListingSession } from "../components/listingSession";
import { HostedSetupChecklist, SetupChecklist } from "../components/SetupChecklist";
import { SkuInventory } from "../components/DuplicateSkuWarning";
import { ListingSidebar } from "../components/ListingSidebar";
import { ListingItemPager } from "../components/ListingItemPager";
import { AssistantThreadPanel } from "../components/sidebar/AssistantThreadPanel";
import { BulkRunBanner } from "../components/sidebar/BulkSelection";
import { DraftHoldTag, DraftScheduleTag } from "../components/sidebar/ListingBits";
import { NavRail } from "../components/sidebar/NavRail";
import { ArrowLeftIcon, HistoryIcon, PlusIcon, SearchIcon, SquarePenIcon } from "lucide-react";
import {
  DEFAULT_SETTINGS_SECTION,
  SETTINGS_SECTION_LABELS,
  type SettingsSearchItem,
  type SettingsSectionId,
} from "../components/settingsNav";
import { ConfirmDialogHost } from "../components/ConfirmDialogHost";
import { PhotoDropOverlay } from "../components/PhotoDropOverlay";
import { canAddPhotos, DRAFT_ONLY_PHOTOS } from "../components/photoAdding";
import { BulkUploadDialog } from "../components/BulkUploadDialog";
import { BulkMarketplaceRuns } from "../components/BulkMarketplaceRuns";
import type { Listing } from "../components/sidebar/listingShelves";
import { useBulkRegenerate } from "../components/useBulkRegenerate";
import { PanelResizeHandle, usePanelCollapsed, usePanelWidth, type PanelWidthLimits } from "../components/PanelResizeHandle";
import { WorkspaceTopbar, stopTitlebarDrag } from "../components/WorkspaceTopbar";
import { MarketplaceActivity } from "../components/MarketplaceActivity";
import { workspaceCrumbs, type WorkspaceView } from "../components/workspaceCrumbs";
import { isConfirmDialogOpen } from "../ui/confirmDialog";
import { isSetupGuideDismissed, reopenGettingStarted } from "../onboarding";
import { toastManager } from "../components/ui/toast";
import { DeleteListingDialog } from "../components/DeleteListingDialog";
import { takeMarketplaceSignIn } from "../lib/marketplaceSignIn";
import { Button } from "../components/ui/button";
import { Dialog, DialogHeader, DialogPanel, DialogPopup, DialogTitle } from "../components/ui/dialog";
import { Empty, EmptyContent, EmptyHeader, EmptyTitle } from "../components/ui/empty";
import { Spinner } from "../components/ui/spinner";
import {
  groupImageFilesByFolder,
  listingTitleForFolder,
  type PhotoFolderGroup,
} from "../photoDrop";
import {
  createBulkPhotoListings,
  type BulkListingUploadResult,
  type BulkUploadDefaults,
  type BulkUploadItem,
} from "../bulkPhotoUpload";
import { marketplaceName } from "../components/marketplaceNames";
import type { ImportMarketplace } from "../api/inventoryImport";
import { ThemeSync } from "../components/ThemeSync";
import { inventoryEmptyTitle } from "./inventoryEmpty";
import { MarketplaceSessionNotice } from "../components/settings/MarketplaceSessionNotice";

import { MobileNav, MobileNavButton, type MobileNavTarget } from "../components/MobileNav";
import type { AttentionTarget } from "../api/home";
import type { ListingDocument } from "../api/types";
import { initialOpenListing, openListingReducer, phonePaneOnOpen } from "./openListing";
import {
  AnalyticsPage, AssistantPage, AutomationsPage, HomePage, InventoryTablePage, SettingsPage,
  pageLoaders, preloadListingCode,
} from "./pageLoaders";
import { ListingChatPane, ListingEditorPane, pageLoading, type ListingPaneActions } from "./ListingPanes";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { setListingSearch, useListingSearch } from "../components/sidebar/listingSearch";
import { flushListingScroll, getListingScroll, setListingScroll } from "../components/sidebar/listingScroll";
import { syncFollowedListing } from "../components/sidebar/sidebarFilters";
import { prefetchListingReads } from "../api/navigationQueries";
import { prefetchPageReads } from "../api/pageQueries";
import { KeptPage } from "./KeptPage";

// A page's code is fetched the first time it is opened. Fetching it once the
// app has settled means a tap does not wait on the network for it.
const FirstRunGuide = lazy(() =>
  import("../components/FirstRunGuide").then((module) => ({ default: module.FirstRunGuide })),
);
const BulkPhotoBatches = lazy(() =>
  import("../components/BulkPhotoStudioDialog").then((module) => ({ default: module.BulkPhotoBatches })),
);
const PAGE_LOADERS = Object.values(pageLoaders);

const ACTIVE_JOB_STATUSES = new Set(["queued", "awaiting_extension", "dispatched"]);
/* Open wider for listing titles; resizing stops where the header controls still fit. */
const SIDEBAR_WIDTH: PanelWidthLimits = { min: 240, max: 420, maxVw: 30 };
const THREADS_WIDTH: PanelWidthLimits = { min: 200, max: 420, maxVw: 30 };
const MAIN_PANEL_MIN_WIDTH = 360;
let setupGuideAutoOpen: boolean | null = null;


export function App() {
  const runtime = useWorkspaceRuntime();
  const queryClient = useQueryClient();
  const isMobile = useMobileLayout();
  const [openListingState, dispatchOpenListing] = useReducer(
    openListingReducer,
    new URLSearchParams(window.location.search).get("listing") || null,
    initialOpenListing,
  );
  const selectedConvId = openListingState?.id ?? null;
  const selectedConvIdRef = useRef(selectedConvId);
  useLayoutEffect(() => { selectedConvIdRef.current = selectedConvId; }, [selectedConvId]);
  const setSelectedConvId = useCallback((id: string) => {
    selectedConvIdRef.current = id;
    dispatchOpenListing({ type: "open", id });
  }, []);
  const clearListingWorkspace = (id: string) => dispatchOpenListing({ type: "clear", id });
  const shellView = selectedConvId || !runtime.views.has("assistant") ? "listings" : "assistant";
  const launchView = !selectedConvId && runtime.views.has("home") ? "home" : shellView;
  const requestedSettings = new URLSearchParams(window.location.search).get("settings");
  const linkedSettingsSection = runtime.hosted && runtime.views.has("settings") && !selectedConvId
    && (requestedSettings === "notifications" || requestedSettings === "connections") ? requestedSettings : null;
  const [activeView, setActiveView] = useState<WorkspaceView>(() =>
    runtime.hosted && runtime.views.has("analytics") && new URLSearchParams(window.location.search).has("oauth_state_id")
      ? "analytics" : linkedSettingsSection ? "settings" : launchView,
  );
  /** Analytics stays mounted after its first visit so its chart and five tabs do not rebuild. */
  const [analyticsMounted, setAnalyticsMounted] = useState(activeView === "analytics");
  /** Where Analytics, Settings and the rest return: the most recent inventory or Assistant view. */
  const shell = useRef<"listings" | "assistant">(shellView);
  const viewBeforeSettings = useRef<WorkspaceView>(launchView);
  const [pickedThreadId, setPickedThreadId] = useState<string | null>(null);
  const [settingsSection, setSettingsSection] = useState<SettingsSectionId>(
    linkedSettingsSection ?? DEFAULT_SETTINGS_SECTION,
  );
  const [settingsTargetId, setSettingsTargetId] = useState<string | null>(null);
  /** Settings → Connections → Import from this marketplace, shown in place of Connections. */
  const [settingsImport, setSettingsImport] = useState<ImportMarketplace | null>(null);
  /** An item opened from an Import screen: Settings and the phone's back button return to that screen. */
  const [importReturn, setImportReturn] = useState<ImportMarketplace | null>(null);
  const [mobilePane, setMobilePane] = useState<"workspace" | "editor">(runtime.hosted ? "editor" : "workspace");
  /** A late listing read must not override a newer pane choice. */
  const paneChoice = useRef(0);
  // A listing link opens the listing itself on phones, with inventory closed.
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const phoneInventory = isMobile && activeView === "listings" && mobileSidebarOpen;
  const [mobileThreadsOpen, setMobileThreadsOpen] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [setupGuideOpen, setSetupGuideOpen] = useState(setupGuideAutoOpen === true);
  const [pendingBulkGroups, setPendingBulkGroups] = useState<PhotoFolderGroup[] | null>(null);
  const mainPanelRef = useRef<HTMLElement>(null);
  const [sidebarWidth, setSidebarWidth] = usePanelWidth("sidebar");
  const [threadsWidth, setThreadsWidth] = usePanelWidth("threads");
  const [sidebarCollapsed, setSidebarCollapsed] = usePanelCollapsed("sidebar");
  // On desktop the listing's chat is a column beside the form, or a pop-up over it when narrow; minimized, it is a pill.
  // Minimizing is remembered; ListingPanes decides per listing whether it opens (and handles ⌘J).
  const [chatMinimized, setChatMinimized] = usePanelCollapsed("listing-chat");
  const setChatOpen = useCallback((open: boolean) => setChatMinimized(!open), [setChatMinimized]);
  // Chat history opens from the History button and starts closed, as a side sheet does.
  const [threadsCollapsed, setThreadsCollapsed] = usePanelCollapsed("assistant-history", true);
  const panelWidthStyle = {
    // A width the seller dragged to wins, unless it would clip the header controls.
    "--sidebar-width": `${Math.max(sidebarWidth ?? 340, SIDEBAR_WIDTH.min)}px`,
    "--sidebar-min-width": `${SIDEBAR_WIDTH.min}px`,
    ...(threadsWidth ? { "--threads-width": `${threadsWidth}px` } : {}),
  } as CSSProperties;

  const { data: status } = useQuery({
    queryKey: ["status"],
    queryFn: ({ signal }) => api.status({ signal }),
    // Not on the feed's timer rule: a deploy writes no change, and this read
    // (a count, not the shop) is how an open tab learns of a new release.
    refetchInterval: (query) => pollMs(query.state.data?.active_job_id ? BUSY_POLL_MS : IDLE_POLL_MS),
  });
  useReloadStaleFrontend(status?.version);
  // Re-reading the whole inventory is the heaviest request Studio makes.
  // Studio's own edits and finished sends (the queue watcher below) refresh it;
  // the poll only backs those up. See inventoryPollMs.
  const inventory = useQuery({
    queryKey: ["conversations"],
    queryFn: ({ signal }) => api.conversations.list({ signal }),
    refetchInterval: (query) => inventoryPollMs(query.state.data, query),
  });
  const conversations = inventory.data;
  const inventoryFailed = inventory.isError && conversations === undefined;
  const inventoryError = inventory.error instanceof Error
    ? inventory.error.message
    : inventory.error
      ? String(inventory.error)
      : null;
  const inventoryReady = conversations !== undefined;
  useLayoutEffect(() => {
    if (!phoneInventory || !inventoryReady) return;
    window.scrollTo(0, getListingScroll("mobile"));
    const remember = () => setListingScroll("mobile", window.scrollY);
    const flush = () => flushListingScroll();
    window.addEventListener("scroll", remember, { passive: true });
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("scroll", remember);
      window.removeEventListener("pagehide", flush);
      flushListingScroll();
    };
  }, [phoneInventory, inventoryReady]);
  const assistantThreads = useQuery({
    queryKey: ["assistant", "threads"],
    queryFn: ({ signal }) => api.assistant.threads({ signal }),
    enabled: runtime.features.has("assistant"),
  });
  // Assistant starts with a blank chat. A thread opens only when the seller picks one or sends the first message.
  const assistantThreadId = pickedThreadId && (
    assistantThreads.data?.some((thread) => thread.id === pickedThreadId) ?? !assistantThreads.isFetched
  )
    ? pickedThreadId
    : null;
  const queue = useQuery({
    queryKey: ["queue"],
    queryFn: ({ signal }) => api.jobs.queue({ signal }),
    refetchInterval: (query) =>
      pollMs(hasOpenJob(query.state.data?.jobs) || query.state.data?.work.length ? BUSY_POLL_MS : IDLE_POLL_MS, query),
  });
  const inventoryLoaded = conversations !== undefined;
  // The runtime object is rebuilt on every render; its names are what matter here.
  const pageViews = [...runtime.views].join(" ");
  const pageFeatures = [...runtime.features].join(" ");
  useEffect(() => {
    if (!inventoryLoaded) return;
    let cancelled = false;
    let idleId: number | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // The pages' first reads go first, so their data is in before a tap opens
    // them; their light page code then loads behind them. Editor/chat and
    // heavy settings/glass engines stay on demand.
    const readPages = () => {
      void prefetchPageReads(queryClient, { views: new Set(pageViews.split(" ")), features: new Set(pageFeatures.split(" ")) }).catch(() => {});
      return Promise.resolve();
    };
    const remaining = [readPages, ...PAGE_LOADERS];
    const schedule = () => {
      if (cancelled || !remaining.length) return;
      const next = () => {
        if (cancelled) return;
        const load = remaining.shift()!;
        void load().catch(() => {}).then(schedule);
      };
      // Warm one page per idle turn so parsing page code cannot crowd out the
      // first interaction or compete with the page the seller opens.
      if (typeof window.requestIdleCallback === "function") {
        idleId = window.requestIdleCallback(next);
      } else {
        timer = setTimeout(next, 200);
      }
    };
    schedule();
    return () => {
      cancelled = true;
      if (idleId !== undefined) window.cancelIdleCallback(idleId);
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [inventoryLoaded, queryClient, pageViews, pageFeatures]);
  const previousQueueJobs = useRef<Map<string, string> | null>(null);
  useEffect(() => {
    if (!queue.data) return;
    const previous = previousQueueJobs.current;
    previousQueueJobs.current = new Map(queue.data.jobs.map((job) => [job.id, job.status]));
    if (!previous) return;
    for (const job of queue.data.jobs) {
      if (!ACTIVE_JOB_STATUSES.has(previous.get(job.id) || "") || ACTIVE_JOB_STATUSES.has(job.status)) continue;
      for (const key of ["jobs", "conversation", "listing", "listing-fields", "fill-log"]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
      refreshInventory(queryClient);
      if (job.status === "completed" || job.status === "failed") {
        toastManager.add({
          type: job.status === "failed" ? "error" : "success",
          title: job.status === "failed"
            ? "Send failed"
            : "Listing saved",
          description: job.last_error || job.listing_title,
        });
      }
    }
  }, [queue.data, queryClient]);

  const providerConfigured = Boolean(status?.provider_configured);
  const needsSetup = !runtime.hosted && (!status || !status.provider_configured || !status.extension_connected);
  const createListingTitle = "New listing";

  useEffect(() => {
    const signIn = takeMarketplaceSignIn();
    if (!signIn) return;
    const name = signIn.marketplace === "ebay" ? "eBay" : "Etsy";
    if (runtime.views.has("settings")) {
      queueMicrotask(() => {
        setSettingsSection("connections");
        setSettingsImport(null);
        setSettingsTargetId(`direct-${signIn.marketplace}`);
        setActiveView("settings");
        setMobilePane(runtime.hosted ? "editor" : "workspace");
        setMobileSidebarOpen(false);
      });
    }
    void api.directConnections.finish(signIn.marketplace, signIn.state, signIn.claim)
      .then((done) => toastManager.add({ type: "success", title: `${name} is connected`, description: done.label ?? undefined }))
      .catch((error: unknown) => toastManager.add({
        type: "error", title: `${name} was not connected`, description: error instanceof Error ? error.message : undefined,
      }))
      .finally(() => void queryClient.invalidateQueries({ queryKey: ["direct-connections"] }));
  }, [queryClient, runtime.hosted, runtime.views]);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (activeView === "listings" && selectedConvId) {
      url.searchParams.set("listing", selectedConvId);
    } else {
      url.searchParams.delete("listing");
    }
    const next = url.pathname + url.search + url.hash;
    window.history.replaceState(window.history.state, "", next);
  }, [activeView, selectedConvId]);

  useEffect(() => {
    if (setupGuideAutoOpen !== null) return;
    if (runtime.hosted || isSetupGuideDismissed()) {
      setupGuideAutoOpen = false;
      return;
    }
    if (!status) return;
    if (status.setup_guide_dismissed || status.provider_configured || (status.conversations ?? 0) > 0) {
      setupGuideAutoOpen = false;
      return;
    }
    setupGuideAutoOpen = true;
    queueMicrotask(() => setSetupGuideOpen(true));
  }, [status, runtime.hosted]);

  const selectedListing = conversations?.find((listing: { id: string }) => listing.id === selectedConvId);
  const openListingId = activeView === "listings" ? selectedConvId : null;
  useLayoutEffect(() => {
    syncFollowedListing(openListingId, openListingId ? selectedListing : undefined);
  }, [openListingId, selectedListing]);
  const settingsLabel = settingsSection === "connections" && settingsImport
    ? `Import from ${marketplaceName(settingsImport)}`
    : SETTINGS_SECTION_LABELS[settingsSection];
  const workspaceTitle = activeView === "home"
    ? "Today"
    : activeView === "settings"
    ? settingsLabel
    : activeView === "analytics"
      ? "Analytics"
      : activeView === "automations"
        ? "Automations"
      : activeView === "assistant"
        ? (assistantThreads.data?.find((thread) => thread.id === assistantThreadId)?.title || "Assistant")
      : activeView === "inventory"
        ? "Inventory"
        : String(selectedListing?.title || "Anteroom");
  const assistantThreadTitle = assistantThreads.data?.find((thread) => thread.id === assistantThreadId)?.title ?? null;
  const crumbs = workspaceCrumbs(
    activeView,
    settingsLabel,
    activeView === "listings" ? selectedListing : null,
    activeView === "assistant" ? assistantThreadTitle : null,
  );
  // The sidebar overlays the workspace on mobile and the editor is its own pane
  // there, so the desktop collapse states only apply to the desktop layout.
  const sidebarHidden = !isMobile && sidebarCollapsed;
  // Nothing to show until the first chat: no button, no empty column.
  const hasChats = Boolean(assistantThreads.data?.length);
  const threadsHidden = !isMobile && (threadsCollapsed || !hasChats);
  const showHistory = () => (isMobile ? setMobileThreadsOpen(true) : setThreadsCollapsed(false));

  const closeMobileSidebar = useCallback(() => setMobileSidebarOpen(false), []);
  // On a phone, Inventory with no listing open is the list itself, never an empty inspector.
  const mobileListOpen = isMobile && (mobileSidebarOpen || (activeView === "listings" && !selectedConvId));

  const goListings = useCallback(() => {
    shell.current = "listings";
    setActiveView("listings");
  }, []);
  const goAssistant = () => {
    if (!runtime.views.has("assistant")) return;
    shell.current = "assistant";
    setActiveView("assistant");
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    setMobileThreadsOpen(false);
    closeMobileSidebar();
  };

  const openSettings = useCallback(() => {
    if (!runtime.views.has("settings")) return;
    if (activeView !== "settings") viewBeforeSettings.current = activeView;
    // Back from an item opened on an Import screen: that screen, as the seller left it.
    const resume = importReturn;
    setImportReturn(null);
    if (resume) setSettingsSection("connections");
    else setSettingsSection(DEFAULT_SETTINGS_SECTION);
    setSettingsImport(resume);
    setSettingsTargetId(null);
    setActiveView("settings");
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    // On mobile, land on the settings section list first so Providers etc. are reachable.
    setMobileSidebarOpen(isMobile && !resume);
  }, [activeView, importReturn, isMobile, runtime.hosted, runtime.views]);

  const closeSettings = useCallback(() => {
    const back = viewBeforeSettings.current;
    setActiveView(back === "settings" ? shell.current : back);
    setSettingsTargetId(null);
    closeMobileSidebar();
  }, [closeMobileSidebar]);

  const openPage = (view: "home" | "analytics" | "automations") => {
    if (!runtime.views.has(view)) return;
    if (view === "analytics") setAnalyticsMounted(true);
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    setActiveView(view);
    closeMobileSidebar();
  };
  const openHome = () => openPage("home");
  const openAnalytics = () => openPage("analytics");
  const openAssistant = () => goAssistant();
  const openShipsFromZip = () => {
    if (activeView !== "settings") viewBeforeSettings.current = activeView;
    setSettingsSection("listings");
    setSettingsImport(null);
    setSettingsTargetId("ships-from-zip");
    setActiveView("settings");
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    closeMobileSidebar();
  };
  const openProviders = () => {
    if (!runtime.views.has("settings")) return;
    if (activeView !== "settings") viewBeforeSettings.current = activeView;
    setSettingsSection("providers");
    setSettingsImport(null);
    setSettingsTargetId(null);
    setActiveView("settings");
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    closeMobileSidebar();
  };
  const openConnections = (targetId?: string) => {
    if (!runtime.views.has("settings")) return;
    if (activeView !== "settings") viewBeforeSettings.current = activeView;
    setSettingsSection("connections");
    setSettingsImport(null);
    setSettingsTargetId(typeof targetId === "string" ? targetId : null);
    setActiveView("settings");
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    closeMobileSidebar();
  };
  const openAutomations = () => openPage("automations");
  const openInventory = () => {
    if (!runtime.views.has("listings")) return;
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    closeMobileSidebar();
    setActiveView("inventory");
  };
  // The table is the inventory's other view; it returns to the list it came from.
  const toggleInventoryTable = () => {
    if (!runtime.views.has("listings")) return;
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    closeMobileSidebar();
    if (activeView === "inventory") goListings();
    else setActiveView("inventory");
  };

  const openListing = useCallback((id: string, tab?: string) => {
    setImportReturn(null);
    preloadListingCode();
    void prefetchListingReads(queryClient, id);
    dispatchOpenListing({ type: "open", id, tab });
    goListings();
    const row = conversations?.find((item) => item.id === id);
    const cached = queryClient.getQueryData<ListingDocument>(["listing", id]);
    const pane = runtime.hosted ? "editor" : phonePaneOnOpen(row, cached);
    const choice = ++paneChoice.current;
    setMobilePane(pane);
    // A draft not read yet may already have copy: once its listing loads, move
    // to the form, unless the seller picked a tab or another listing first.
    if (pane === "workspace" && !cached) {
      void queryClient.fetchQuery({ queryKey: ["listing", id], queryFn: ({ signal }) => api.listings.get(id, { signal }), retry: false })
        .then((listing) => {
          if (paneChoice.current === choice && phonePaneOnOpen(row, listing) === "editor") setMobilePane("editor");
        }, () => {});
    }
    closeMobileSidebar();
  }, [goListings, closeMobileSidebar, queryClient, runtime.hosted, conversations]);

  const navigateAttention = useCallback((target: AttentionTarget) => {
    if (target.view === "listings" && target.conversation_id) {
      openListing(target.conversation_id);
      return;
    }
    if (target.view === "settings") {
      if (!runtime.views.has("settings")) return;
      if (activeView !== "settings") viewBeforeSettings.current = activeView;
      setSettingsSection(target.settings_section ?? "connections");
      setSettingsImport(null);
      setSettingsTargetId(target.target_id ?? null);
      setActiveView("settings");
      setMobilePane(runtime.hosted ? "editor" : "workspace");
      closeMobileSidebar();
      return;
    }
    if (target.view === "automations") {
      if (!runtime.views.has("automations")) return;
      setActiveView("automations");
      setMobilePane(runtime.hosted ? "editor" : "workspace");
      closeMobileSidebar();
    }
  }, [activeView, closeMobileSidebar, openListing, runtime.hosted, runtime.views]);

  const handleSettingsSectionChange = (section: SettingsSectionId) => {
    setSettingsSection(section);
    setSettingsImport(null);
    setSettingsTargetId(null);
    closeMobileSidebar();
  };

  const handleSettingsSearchResult = (item: SettingsSearchItem) => {
    setSettingsSection(item.section);
    setSettingsImport(item.importMarketplace ?? null);
    setSettingsTargetId(item.importMarketplace ? null : item.targetId || item.id);
    closeMobileSidebar();
  };

  // Compare and Open item on an Import screen open the item; Settings comes back to the screen.
  const openListingFromSettings = (id: string) => {
    openListing(id);
    if (settingsSection === "connections" && settingsImport) setImportReturn(settingsImport);
  };

  const [prevIsMobile, setPrevIsMobile] = useState(isMobile);
  if (isMobile !== prevIsMobile) {
    setPrevIsMobile(isMobile);
    if (!isMobile) setMobileSidebarOpen(false);
  }

  useEffect(() => {
    if (!isMobile || !mobileSidebarOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileSidebarOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isMobile, mobileSidebarOpen]);

  useEffect(() => {
    if (activeView === "listings" || activeView === "assistant") return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || isConfirmDialogOpen()) return;
      if (isMobile && mobileSidebarOpen) return;
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)
      ) {
        return;
      }
      // An Import screen steps back to Connections first, like its Back button.
      if (activeView === "settings" && settingsSection === "connections" && settingsImport) setSettingsImport(null);
      else if (activeView === "settings") closeSettings();
      else setActiveView(shell.current);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeView, closeSettings, isMobile, mobileSidebarOpen, settingsSection, settingsImport]);

  const showMailToolbar = activeView === "listings" && mobileListOpen;

  /** Phone pages open from the navigation drawer; a listing and a settings section step back to their list. */
  const navigateMobile = (target: MobileNavTarget) => {
    if (!runtime.views.has(target)) return;
    setMobilePane(runtime.hosted ? "editor" : "workspace");
    setMobileThreadsOpen(false);
    if (target === "assistant") goAssistant();
    else if (target === "settings") openSettings();
    else if (target === "listings") {
      goListings();
      setMobileSidebarOpen(true);
    } else {
      if (target === "analytics") setAnalyticsMounted(true);
      setActiveView(target);
      closeMobileSidebar();
    }
  };
  const mobileBack: { label: string; action: "openSettings" | "openSidebar" | "clearImport" | "openInventory" } | null =
    activeView === "listings" && importReturn
      ? { label: `Back to Import from ${marketplaceName(importReturn)}`, action: "openSettings" }
      : activeView === "listings"
      ? { label: "Inventory", action: "openSidebar" }
      : activeView === "settings" && settingsSection === "connections" && settingsImport
        ? { label: "Back to Connections", action: "clearImport" }
      : activeView === "settings"
        ? { label: "Settings", action: "openSidebar" }
      : activeView === "inventory"
        ? { label: "Inventory", action: "openInventory" }
        : null;
  const handleMobileBack = () => {
    if (!mobileBack) return;
    if (mobileBack.action === "openSettings") openSettings();
    else if (mobileBack.action === "openSidebar") setMobileSidebarOpen(true);
    else if (mobileBack.action === "clearImport") setSettingsImport(null);
    else { goListings(); setMobileSidebarOpen(true); }
  };

  const openSidebarForSearch = useCallback(() => {
    if (isMobile) setMobileSidebarOpen(true);
  }, [isMobile]);

  // The draft New listing just made, until the seller moves on from it. Left
  // without a photo or a typed word, it is discarded (see blankDraft.ts).
  const freshDraftId = useRef<string | null>(null);
  const discardFreshDraft = useCallback((id: string) => {
    void discardBlankDraft(id, api.conversations.discardBlank, {
      // Navigation can reopen this listing while its last save or upload settles.
      shouldDiscard: () => selectedConvIdRef.current !== id,
    }).then((discarded) => {
      if (discarded) void refreshInventoryNow(queryClient).catch(() => {});
    });
  }, [queryClient]);
  const discardBlankOrigin = useCallback((originId: string | null | undefined, nextId: string) => {
    const target = bulkOriginToDiscard(originId, nextId);
    if (!target) return;
    if (freshDraftId.current === target) freshDraftId.current = null;
    discardFreshDraft(target);
  }, [discardFreshDraft]);
  useEffect(() => {
    const fresh = freshDraftId.current;
    if (!fresh || fresh === selectedConvId) return;
    freshDraftId.current = null;
    discardFreshDraft(fresh);
  }, [selectedConvId, discardFreshDraft]);
  useEffect(() => {
    // Registered after the unsaved-work guard, so a typed field has already started saving.
    const onPageHide = (event: PageTransitionEvent) => {
      const fresh = freshDraftId.current;
      if (!fresh || event.persisted) return;
      if (discardBlankDraftOnExit(fresh, (id) => api.conversations.discardBlank(id, { keepalive: true }))) {
        freshDraftId.current = null;
      }
    };
    window.addEventListener("pagehide", onPageHide);
    return () => window.removeEventListener("pagehide", onPageHide);
  }, []);

  const createConv = useMutation({
    mutationFn: () => api.conversations.create({ title: "New Listing" }),
    onSuccess: (conv) => {
      void refreshInventoryNow(queryClient).catch(() => {});
      const previous = freshDraftId.current;
      freshDraftId.current = conv.id;
      setSelectedConvId(conv.id);
      if (previous && previous !== conv.id) discardFreshDraft(previous);
      goListings();
      setMobilePane(runtime.hosted ? "editor" : "workspace");
      setMobileSidebarOpen(false);
    },
    onError: (err: Error) => {
      toastManager.add({
        type: "error",
        title: "Could not start a new listing",
        description: err.message || "Check your connection and try again.",
      });
    },
  });
  const createListing = () => {
    if (createConv.isPending) return false;
    createConv.mutate();
    return true;
  };

  const bulk = useBulkRegenerate((id) => activeView === "listings" && selectedConvId === id);
  // Each batch runs independently, so a running batch never blocks starting one for other drafts.
  const [bulkPhotoBatches, setBulkPhotoBatches] = useState<{ id: number; listings: Listing[] }[]>([]);
  const nextPhotoBatch = useRef(0);
  const startPhotoBatch = (listings: Listing[]) => {
    const id = ++nextPhotoBatch.current;
    setBulkPhotoBatches((batches) => [...batches, { id, listings }]);
  };
  const [bulkProgressOpen, setBulkProgressOpen] = useState(false);
  const [bulkDrafts, setBulkDrafts] = useState<Record<string, { title: string; status: string; retry?: boolean }>>({});
  // Bulk-uploaded drafts already carry their SKUs and measurements, so they generate straight away.
  const generateBatch = async (uploaded: BulkListingUploadResult[], retryTitle?: string) => {
    if (!runtime.features.has("generation")) return;
    const listings = uploaded.flatMap((listing) => (
      listing.convId && listing.count > 0
        ? [{ convId: listing.convId, title: retryTitle ?? listingTitleForFolder(listing.folder) }]
        : []
    ));
    if (!listings.length) return;
    setBulkProgressOpen(true);
    const ids = listings.map((listing) => listing.convId);
    const titles = new Map(listings.map((listing) => [listing.convId, listing.title]));
    setBulkDrafts((previous) => ({
      ...previous,
      ...Object.fromEntries(listings.map(({ convId, title }) => [convId, { title, status: "Starting" }])),
    }));
    await Promise.all(ids.map(async (id) => {
      const result = await bulk.start([id], titles, "generate");
      if (!result) return;
      const saved = result.completed.includes(id);
      setBulkDrafts((previous) => ({
        ...previous,
        [id]: {
          title: titles.get(id) || "Draft",
          status: saved ? "Draft saved" : result.failed[0]?.message || "Generation stopped",
          retry: !saved,
        },
      }));
      void queryClient.invalidateQueries({ queryKey: ["listing", id] });
      refreshInventory(queryClient);
    }));
  };

  // Photos dropped anywhere in the window land on the open listing; with no
  // listing open the drop starts one, the same as "New listing" then Add Photos.
  // Multiple folders (Finder multi-select or a parent of item folders) each
  // become their own draft — a bulk upload — instead of one mixed listing.
  const dropPhotos = useMutation({
    mutationFn: async (
      upload:
        | { files: File[] }
        | { items: BulkUploadItem[]; bulkDefaults: BulkUploadDefaults; generate: boolean },
    ) => {
      if ("items" in upload) {
        const originConvId = selectedConvIdRef.current;
        const listings = await createBulkPhotoListings(upload.items, upload.bulkDefaults, api.conversations, {
          onListing: upload.generate
            ? (listing) => { if (listing.convId && listing.count > 0) void generateBatch([listing]); }
            : undefined,
        });
        return { mode: "bulk" as const, listings, originConvId };
      }

      const { files } = upload;
      const groups = groupImageFilesByFolder(files);
      const only = groups[0]?.files || files;
      const openConvId = selectedConvId;
      const title =
        !openConvId && groups[0]?.folder
          ? listingTitleForFolder(groups[0].folder)
          : "New Listing";
      const convId = openConvId || (await api.conversations.create({ title })).id;
      const result = await api.conversations.uploadPhotos(convId, only);
      return {
        mode: "single" as const,
        convId,
        created: !openConvId,
        count: result.count,
        errors: result.errors || [],
      };
    },
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
      if (result.mode === "bulk") {
        const createdIds = result.listings.flatMap((row) => (row.convId ? [row.convId] : []));
        for (const id of createdIds) {
          queryClient.invalidateQueries({ queryKey: ["photos", id] });
        }
        const first = createdIds[0];
        if (first) {
          setSelectedConvId(first);
          setMobileSidebarOpen(false);
          goListings();
          setMobilePane(runtime.hosted ? "editor" : "workspace");
          discardBlankOrigin(result.originConvId, first);
        }
        const totalPhotos = result.listings.reduce((sum, row) => sum + row.count, 0);
        const errors = result.listings.flatMap((row) => row.errors);
        const title = `Started ${createdIds.length} ${createdIds.length === 1 ? "listing" : "listings"}`;
        const description = `Added ${totalPhotos} photo${totalPhotos === 1 ? "" : "s"} from separate folders.`;
        if (errors.length) {
          toastManager.add({ type: "error", title, description: errors.join("; ") });
          return;
        }
        toastManager.add({ type: "success", title, description });
        return;
      }

      const { convId, created, count, errors } = result;
      queryClient.invalidateQueries({ queryKey: ["photos", convId] });
      if (created) {
        setSelectedConvId(convId);
        setMobileSidebarOpen(false);
      }
      if (created || activeView !== "listings") {
        goListings();
        setMobilePane(runtime.hosted ? "editor" : "workspace");
      }
      const title = `Added ${count} photo${count === 1 ? "" : "s"}`;
      if (errors.length) {
        toastManager.add({ type: "error", title, description: errors.join("; ") });
        return;
      }
      toastManager.add({ type: "success", title, description: created ? "Started a new listing for them." : undefined });
    },
    onError: (err: Error) => {
      toastManager.add({ type: "error", title: "Could not add photos", description: err.message });
    },
  });

  const [deletingListing, setDeletingListing] = useState<{ id: string; title: string } | null>(null);

  const deleteListing = useCallback((id: string, title: string) => {
    setDeletingListing({ id, title });
  }, []);

  const handleListingDeleted = useCallback((convId: string) => {
    dispatchOpenListing({ type: "close", id: convId });
    if (selectedConvId === convId) {
      setMobilePane(runtime.hosted ? "editor" : "workspace");
      if (isMobile) setMobileSidebarOpen(true);
    }
  }, [isMobile, runtime.hosted, selectedConvId]);

  // The open listing's panes get one stable set of actions; each call reads
  // the workspace as it is now, so the panes need not re-render when it changes.
  const paneHandlers = useRef<Omit<ListingPaneActions, "dispatch"> | null>(null);
  useLayoutEffect(() => {
    paneHandlers.current = {
      askChat: (id, text) => {
        dispatchOpenListing({ type: "message", id, value: text });
        setMobilePane(runtime.hosted ? "editor" : "workspace");
        setChatOpen(true);
      },
      cleared: clearListingWorkspace,
      deleteListing,
      editInventoryLocation: openShipsFromZip,
      openConnections: (targetId) => openConnections(targetId),
      openProviders,
      bulkListingCreated: (listing, generate) => {
        if (generate) void generateBatch([listing]);
      },
      bulkCreated: (listings, generate, originConvId) => {
        if (generate) void generateBatch(listings);
        const first = listings.find((listing) => listing.convId)?.convId;
        if (!first) return;
        const previous = originConvId ?? selectedConvIdRef.current;
        setSelectedConvId(first);
        goListings();
        setMobilePane(runtime.hosted ? "editor" : "workspace");
        setMobileSidebarOpen(false);
        discardBlankOrigin(previous, first);
      },
    };
  });
  const paneActions = useMemo<ListingPaneActions>(() => ({
    dispatch: dispatchOpenListing,
    askChat: (id, text) => paneHandlers.current?.askChat(id, text),
    cleared: (id) => paneHandlers.current?.cleared(id),
    deleteListing: (id, title) => paneHandlers.current?.deleteListing(id, title),
    editInventoryLocation: () => paneHandlers.current?.editInventoryLocation(),
    openConnections: (targetId) => paneHandlers.current?.openConnections(targetId),
    openProviders: () => paneHandlers.current?.openProviders?.(),
    bulkCreated: (listings, generate, originConvId) => paneHandlers.current?.bulkCreated(listings, generate, originConvId),
    bulkListingCreated: (listing, generate, originConvId) => paneHandlers.current?.bulkListingCreated(listing, generate, originConvId),
  }), []);
  const generation = runtime.features.has("generation");
  const activity = runtime.actionMarketplaces.size > 0
    ? <MarketplaceActivity jobs={queue.data?.jobs} checkedAt={queue.dataUpdatedAt} onOpen={openListing} />
    : null;

  const bulkDraftEntries = Object.entries(bulkDrafts);
  const hasBulkDrafts = bulkDraftEntries.length > 0;
  const bulkDraftsRunning = bulkDraftEntries.some(([id]) => bulk.pendingIds.includes(id));
  const bulkDraftsSaved = bulkDraftEntries.filter(([, row]) => row.status === "Draft saved").length;
  const bulkGenerationButton = hasBulkDrafts ? (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className="[-webkit-app-region:no-drag]"
      onMouseDown={stopTitlebarDrag}
      onClick={() => setBulkProgressOpen(true)}
    >
      {bulkDraftsRunning ? <Spinner size="xs" tone="muted" aria-hidden="true" role="presentation" aria-label={undefined} /> : null}
      Bulk generation
    </Button>
  ) : null;
  const desktopActivity = (activity || bulkGenerationButton) ? (
    <>
      {bulkGenerationButton}
      {activity}
    </>
  ) : null;

  const sidebarBulkBarHidden = isMobile ? !mobileListOpen : sidebarHidden || activeView === "settings";
  const bulkBanner = bulk.running && sidebarBulkBarHidden ? <BulkRunBanner bulk={bulk} /> : null;
  const bulkDraftsStrip = isMobile && hasBulkDrafts && !mobileListOpen ? (
    <div
      className="flex shrink-0 items-center justify-between gap-2 border-b border-border bg-card/40 px-3 py-2"
      role="region"
      aria-label="Bulk generation progress"
    >
      <span className="flex min-w-0 items-center gap-2 truncate text-xs font-medium text-foreground tabular-nums">
        {bulkDraftsRunning ? <Spinner size="xs" tone="muted" aria-hidden="true" role="presentation" aria-label={undefined} className="shrink-0" /> : null}
        {bulkDraftsRunning
          ? `Generating ${bulkDraftEntries.length} ${bulkDraftEntries.length === 1 ? "draft" : "drafts"}`
          : `${bulkDraftsSaved} of ${bulkDraftEntries.length} ${bulkDraftEntries.length === 1 ? "draft" : "drafts"} saved`}
      </span>
      <Button type="button" variant="outline" size="xs" onClick={() => setBulkProgressOpen(true)}>
        Bulk generation
      </Button>
    </div>
  ) : null;

  const listingSchedule = activeView === "listings" && !mobileListOpen && selectedListing
    && (selectedListing.scheduled_publish_at || selectedListing.draft_hold_reason) ? (
    <div role="status" aria-label="Draft schedule" className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-border px-3 py-2">
      {selectedListing.draft_hold_reason ? <DraftHoldTag reason={selectedListing.draft_hold_reason} /> : null}
      {selectedListing.scheduled_publish_at ? <DraftScheduleTag publishAt={selectedListing.scheduled_publish_at} /> : null}
    </div>
  ) : null;

  return (
    <SkuInventory listings={conversations}>
    <div className={`app-shell${phoneInventory ? " phone-inventory" : ""}`} style={panelWidthStyle}>
      {runtime.features.has("marketplace_sessions") && <MarketplaceSessionNotice />}
      <WorkspaceTopbar
        accountControls={isMobile ? undefined : runtime.accountControls}
        activity={isMobile ? undefined : desktopActivity}
        navigation={
          !isMobile && activeView === "listings" && selectedConvId ? (
            <ListingItemPager
              conversations={conversations}
              selectedConvId={selectedConvId}
              active={true}
              variant="desktop"
              onSelect={openListing}
            />
          ) : undefined
        }
        crumbs={crumbs}
        sidebarOpen={!sidebarHidden}
        onToggleSidebar={() => setSidebarCollapsed(!sidebarCollapsed)}
        rightPanel={
          activeView === "assistant" && hasChats
            ? {
                open: !threadsHidden,
                name: "chat history",
                controls: "assistant-threads",
                onToggle: () => setThreadsCollapsed(!threadsCollapsed),
                icon: <HistoryIcon className="size-4" />,
                actions: (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="[-webkit-app-region:no-drag]"
                    disabled={!assistantThreadId}
                    onMouseDown={stopTitlebarDrag}
                    onClick={() => setPickedThreadId(null)}
                  >
                    <SquarePenIcon />
                    New chat
                  </Button>
                ),
              }
            : null
        }
      />
      {/* On phones CSS places the account menu at the end of the page header row, which leaves room for it. */}
      {runtime.hosted && isMobile && <div className="cloud-mobile-account">{runtime.accountControls}</div>}
      <div
        className={`app-content mobile-pane-${activeView === "listings" ? mobilePane : "workspace"}${mobileListOpen ? " mobile-sidebar-open" : ""}${sidebarHidden ? " sidebar-collapsed" : ""}`}
      >
        {isMobile ? null : (
          <NavRail
            activeView={activeView}
            onOpenHome={openHome}
            onOpenInventory={openInventory}
            onOpenAnalytics={openAnalytics}
            onOpenAutomations={openAutomations}
            onOpenAssistant={openAssistant}
            onOpenSettings={openSettings}
          />
        )}
        <ListingSidebar
          conversations={conversations}
          loadFailed={inventoryFailed}
          selectedConvId={selectedConvId}
          activeView={activeView}
          settingsSection={settingsSection}
          hidden={sidebarHidden}
          mobileOpen={!isMobile || mobileListOpen}
          emptyState={
            isMobile && activeView === "listings" && !selectedConvId && !needsSetup && runtime.hosted && status !== undefined && conversations !== undefined && conversations.length === 0 ? (
              <HostedSetupChecklist
                managedAI={runtime.features.has("managed_ai")}
                providerConfigured={providerConfigured}
                creating={createConv.isPending}
                onOpenProviders={openProviders}
                onOpenConnections={openConnections}
                onCreate={createListing}
              />
            ) : undefined
          }
          onSearch={openSidebarForSearch}
          onSelect={openListing}
          onDelete={deleteListing}
          onCreate={createListing}
          creating={createConv.isPending}
          onToggleInventoryTable={toggleInventoryTable}
          onOpenMobileNav={() => setMobileNavOpen(true)}
          onCloseSettings={closeSettings}
          onSettingsSectionChange={handleSettingsSectionChange}
          onSettingsSearchResult={handleSettingsSearchResult}
          onEditPhotos={startPhotoBatch}
          bulk={bulk}
        />
        {sidebarHidden ? null : (
          <PanelResizeHandle
            label="Resize listings sidebar"
            panel="before"
            width={sidebarWidth}
            onResize={setSidebarWidth}
            absorberRef={mainPanelRef}
            absorberMin={MAIN_PANEL_MIN_WIDTH}
            {...SIDEBAR_WIDTH}
          />
        )}

        <div className="workspace-frame">
          <header className="mobile-workspace-bar">
            {mobileBack ? (
              <button
                type="button"
                className="sidebar-icon-btn sidebar-toggle"
                aria-label={mobileBack.label}
                title={mobileBack.label}
                onClick={handleMobileBack}
              >
                <ArrowLeftIcon className="size-4.5" />
              </button>
            ) : (
              <MobileNavButton onClick={() => setMobileNavOpen(true)} />
            )}
            <div className="mobile-workspace-title" data-mobile-title>{workspaceTitle}</div>
            {isMobile && activity}
            {isMobile && activeView === "listings" && selectedConvId ? (
              <ListingItemPager
                conversations={conversations}
                selectedConvId={selectedConvId}
                active={!mobileListOpen}
                variant="mobile"
                onSelect={openListing}
              />
            ) : null}
            {activeView === "assistant" && hasChats ? (
              <button
                type="button"
                className="sidebar-icon-btn mobile-workspace-settings"
                title="Chat history"
                aria-label={mobileThreadsOpen ? "Hide chat history" : "Show chat history"}
                aria-expanded={mobileThreadsOpen}
                aria-controls="assistant-threads"
                onClick={() => setMobileThreadsOpen((open) => !open)}
              >
                <HistoryIcon className="size-4.5" />
              </button>
            ) : null}
            {activeView === "listings" && selectedConvId ? (
              <div className="mobile-workspace-panes" role="tablist" aria-label="Listing views">
                {runtime.features.has("generation") && <>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mobilePane === "workspace"}
                  title="Ant, the AI listing assistant"
                  className={mobilePane === "workspace" ? "selected" : ""}
                  onClick={() => { paneChoice.current++; setMobilePane("workspace"); }}
                >
                  <span className="inline-flex items-center gap-1.5 align-middle"><AntAvatar convId={selectedConvId} />Ant</span>
                </button></>}
                <button
                  type="button"
                  role="tab"
                  aria-selected={mobilePane === "editor"}
                  className={mobilePane === "editor" ? "selected" : ""}
                  onClick={() => { paneChoice.current++; setMobilePane("editor"); }}
                >
                  Listing
                </button>
              </div>
            ) : null}
          </header>
          {isMobile && bulkBanner}
          {isMobile && bulkDraftsStrip}
          {isMobile && listingSchedule}
          <div className="workspace-body">
            <main className="panel main-panel" ref={mainPanelRef}>
              {!isMobile && bulkBanner}
              {!isMobile && listingSchedule}
              <ErrorBoundary label="This page" resetKey={activeView === "settings" ? `settings:${settingsSection}` : activeView}>
                {activeView === "home" ? (
                  <Suspense fallback={pageLoading}>
                    <HomePage
                      onNavigateAttention={navigateAttention}
                      onboarding={{
                        providerConfigured,
                        extensionConnected: Boolean(status?.extension_connected),
                        inventoryCount: conversations?.length ?? status?.conversations,
                        creating: createConv.isPending,
                        onOpenProviders: openProviders,
                        onOpenConnections: openConnections,
                        onCreateListing: createListing,
                        onImportListings: () => openConnections("accounts"),
                        onStartGuide: !runtime.hosted ? () => setSetupGuideOpen(true) : undefined,
                      }}
                    />
                  </Suspense>
                ) : activeView === "settings" ? (
                  <Suspense fallback={pageLoading}>
                    <SettingsPage
                      onOpenListing={openListingFromSettings}
                      importMarketplace={settingsImport}
                      onOpenImport={setSettingsImport}
                      onCloseImport={() => setSettingsImport(null)}
                      section={settingsSection}
                      targetId={settingsTargetId}
                      onTargetHandled={() => setSettingsTargetId(null)}
                      onOpenSetupGuide={() => setSetupGuideOpen(true)}
                      onShowGettingStarted={() => {
                        reopenGettingStarted();
                        openHome();
                      }}
                    />
                  </Suspense>
                ) : activeView === "analytics" ? null : activeView === "automations" ? (
                  <Suspense fallback={pageLoading}>
                    <AutomationsPage onOpenListing={openListing} />
                  </Suspense>
                ) : activeView === "assistant" ? (
                  <Suspense fallback={pageLoading}>
                    <AssistantPage
                      onOpenProviders={openProviders}
                      onOpenListing={openListing}
                      hasInventory={conversations === undefined ? true : conversations.length > 0}
                      threadId={assistantThreadId}
                      onThreadReady={setPickedThreadId}
                      onShowHistory={showHistory}
                    />
                  </Suspense>
                ) : activeView === "inventory" ? (
                  <Suspense fallback={pageLoading}>
                    <InventoryTablePage
                      conversations={conversations}
                      loadFailed={inventoryFailed}
                      loadError={inventoryError}
                      retrying={inventory.isFetching}
                      onRetry={() => { void inventory.refetch(); }}
                      onOpenListing={openListing}
                      onCreateListing={createListing}
                      creating={createConv.isPending}
                      onImportListings={() => openConnections("accounts")}
                      sidebarSearch={!isMobile && !sidebarHidden}
                    />
                  </Suspense>
                ) : selectedConvId ? null : needsSetup ? (
                  <SetupChecklist
                    providerConfigured={providerConfigured}
                    chromeAvailable={status?.chrome_available !== false}
                    extensionConnected={Boolean(status?.extension_connected)}
                    creating={createConv.isPending}
                    onOpenSettings={openSettings}
                    onOpenConnections={() => openConnections("accounts")}
                    onStartGuide={() => setSetupGuideOpen(true)}
                    onCreate={createListing}
                  />
                ) : !isMobile && runtime.hosted && status !== undefined && conversations !== undefined && conversations.length === 0 ? (
                  <HostedSetupChecklist
                    managedAI={runtime.features.has("managed_ai")}
                    providerConfigured={providerConfigured}
                    creating={createConv.isPending}
                    onOpenProviders={openProviders}
                    onOpenConnections={openConnections}
                    onCreate={createListing}
                  />
                ) : (
                  <Empty className="flex-1 overflow-y-auto">
                    <EmptyHeader>
                      <EmptyTitle>{inventoryEmptyTitle(conversations?.length)}</EmptyTitle>
                    </EmptyHeader>
                    <EmptyContent className="max-w-md">
                      <Button
                        type="button"
                        size="sm"
                        disabled={createConv.isPending}
                        title={createListingTitle}
                        onClick={createListing}
                      >
                        <PlusIcon />
                        Create a listing
                      </Button>
                    </EmptyContent>
                  </Empty>
                )}
              </ErrorBoundary>
              {runtime.views.has("analytics") && (analyticsMounted || activeView === "analytics") ? (
                <KeptPage active={activeView === "analytics"} errorLabel="Analytics">
                  <Suspense fallback={pageLoading}>
                    <AnalyticsPage onOpenListing={openListing} />
                  </Suspense>
                </KeptPage>
              ) : null}
              {selectedConvId && (
                <div hidden={activeView !== "listings"} className="listing-workspace">
                  {openListingState && (
                    <div className="listing-workspace-main listing-session" key={`${openListingState.id}:${openListingState.nonce}`}>
                      <ListingSession active={activeView === "listings"}>
                        {isMobile ? (
                          <div className="chat-column">
                            {mobilePane === "workspace" && activeView === "listings" && !mobileSidebarOpen
                              ? <h1 className="sr-only">{workspaceTitle}</h1>
                              : null}
                            {generation && <ListingChatPane listing={openListingState} actions={paneActions} />}
                          </div>
                        ) : (
                          <ListingEditorPane
                            listing={openListingState}
                            actions={paneActions}
                            chatOpen={generation ? !chatMinimized : undefined}
                            onChatOpenChange={generation ? setChatOpen : undefined}
                            hideHeading={activeView !== "listings"}
                          />
                        )}
                      </ListingSession>
                    </div>
                  )}
                </div>
              )}
            </main>

            {/* On a phone the form is its own pane; on desktop it is the main panel. */}
            {/* With no listing open, a phone shows the inventory list instead (mobileListOpen). */}
            {isMobile && openListingState && (
              <aside id="listing-inspector" className="panel detail-panel" hidden={activeView !== "listings"}>
                <div className="listing-session" key={`${openListingState.id}:${openListingState.nonce}`}>
                  <ListingSession active={activeView === "listings"}>
                    <ListingEditorPane
                      listing={openListingState}
                      actions={paneActions}
                      hideHeading={activeView !== "listings" || mobilePane !== "editor" || mobileSidebarOpen}
                    />
                  </ListingSession>
                </div>
              </aside>
            )}

            {activeView === "assistant" && !threadsHidden && !isMobile && (
              <PanelResizeHandle
                label="Resize chats"
                panel="after"
                width={threadsWidth}
                onResize={setThreadsWidth}
                absorberRef={mainPanelRef}
                absorberMin={MAIN_PANEL_MIN_WIDTH}
                {...THREADS_WIDTH}
              />
            )}
            {activeView === "assistant" && !threadsHidden && (
              <AssistantThreadPanel
                selectedId={assistantThreadId}
                onSelect={setPickedThreadId}
                mobileOpen={isMobile ? mobileThreadsOpen : undefined}
                onCloseMobile={() => setMobileThreadsOpen(false)}
              />
            )}
          </div>
        </div>
      </div>

      {showMailToolbar && (
        <nav className="mobile-mail-toolbar" aria-label="Search and create listings">
          <label className="mobile-mail-search">
            <SearchIcon className="size-4.5 shrink-0" />
            <MobileListingSearch />
          </label>
          <button
            type="button"
            className="mobile-mail-btn"
            title={createListingTitle}
            aria-label={createListingTitle}
            disabled={createConv.isPending}
            onClick={createListing}
          >
            <SquarePenIcon className="size-5" />
          </button>
        </nav>
      )}
      <PhotoDropOverlay
        title={
          selectedConvId
            ? `Drop photos into ${String(selectedListing?.title || "this listing")}`
            : "Drop photos to start a new listing"
        }
        hint="Drop several folders for one draft each · JPG, PNG, WEBP or HEIC · up to 20 per listing"
        busy={dropPhotos.isPending}
        busyLabel="Adding photos…"
        onFiles={(files) => {
          const groups = groupImageFilesByFolder(files);
          if (groups.length > 1) {
            setPendingBulkGroups(groups);
            return;
          }
          if (selectedConvId && !canAddPhotos(runtime.hosted, selectedListing?.status)) {
            toastManager.add({ type: "info", title: "Photos not added", description: DRAFT_ONLY_PHOTOS });
            return;
          }
          dropPhotos.mutate({ files });
        }}
      />
      {bulkPhotoBatches.length > 0 && (
        <Suspense fallback={null}>
          <BulkPhotoBatches batches={bulkPhotoBatches}
            onDone={(id) => setBulkPhotoBatches((batches) => batches.filter((batch) => batch.id !== id))} />
        </Suspense>
      )}
      <BulkMarketplaceRuns />
      {deletingListing ? (
        <DeleteListingDialog
          conversationId={deletingListing.id}
          title={deletingListing.title}
          onClose={() => setDeletingListing(null)}
          onDeleted={handleListingDeleted}
        />
      ) : null}
      {pendingBulkGroups ? (
        <BulkUploadDialog
          groups={pendingBulkGroups}
          onCancel={() => setPendingBulkGroups(null)}
          onConfirm={(bulkDefaults, items, generate) => {
            setPendingBulkGroups(null);
            dropPhotos.mutate({ items, bulkDefaults, generate });
          }}
        />
      ) : null}
      {hasBulkDrafts && (
        <Dialog open={bulkProgressOpen} onOpenChange={setBulkProgressOpen}>
          <DialogPopup>
            <DialogHeader><DialogTitle>Bulk generation</DialogTitle></DialogHeader>
            <DialogPanel>
            <ul className="space-y-3">
              {bulkDraftEntries.map(([id, row]) => {
                const progress = bulk.run?.active.get(id);
                const phase = progress?.phase;
                const running = bulk.pendingIds.includes(id);
                return (
                  <li key={id} className="space-y-1">
                    <Button variant="ghost" onClick={() => { setBulkProgressOpen(false); openListing(id); }}>
                      {row.title}
                    </Button>
                    <p role="status">{phase === "finishing" ? "Finishing draft" : progress?.waiting ? "Waiting" : running ? "Generating" : row.status}</p>
                    {phase === "generating" && (progress?.waiting || progress?.started) && (
                      <Button variant="outline" onClick={() => {
                        if (progress.waiting) {
                          bulk.cancelSubmission(id);
                          return;
                        }
                        void api.conversations.cancelGeneration(id).catch((error: unknown) => {
                          toastManager.add({ type: "error", title: "Could not stop generation", description: String(error) });
                        });
                      }}>Cancel</Button>
                    )}
                    {row.retry && !running && (
                      <Button variant="outline" onClick={() => {
                        void generateBatch([{ convId: id, count: 1, errors: [], folder: null }], row.title);
                      }}>Retry</Button>
                    )}
                  </li>
                );
              })}
            </ul>
            </DialogPanel>
          </DialogPopup>
        </Dialog>
      )}
      {isMobile ? (
        <MobileNav
          open={mobileNavOpen}
          onOpenChange={setMobileNavOpen}
          activeView={activeView}
          onNavigate={navigateMobile}
        />
      ) : null}
      <ThemeSync />
      <ConfirmDialogHost />
      {setupGuideOpen ? (
        <Suspense fallback={null}>
          <FirstRunGuide
            providerConfigured={providerConfigured}
            chromeAvailable={status?.chrome_available !== false}
            extensionConnected={Boolean(status?.extension_connected)}
            creating={createConv.isPending}
            onClose={() => setSetupGuideOpen(false)}
            onCreateListing={createListing}
            onOpenConnections={() => openConnections("accounts")}
          />
        </Suspense>
      ) : null}
    </div>
    </SkuInventory>
  );
}

/** The phone toolbar's search box; it shares the sidebar's search text. */
function MobileListingSearch() {
  const query = useListingSearch();
  return (
    <input
      type="search"
      value={query}
      onChange={(e) => setListingSearch(e.target.value)}
      placeholder="Search"
      aria-label="Search listings"
    />
  );
}
