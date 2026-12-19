import { listingScreenRead } from "./listingScreen";
import { reportError } from "./errorReports";
import type {
  FormRefreshInput, FormRefreshResult, ListRequest,
} from "./contract.gen";
import type { AttentionItem, AttentionPreferencesInput, AttentionPreferencesResult, AttentionResolveInput, AttentionResolveResult, AttentionRestoreInput, AttentionRestoreResult, AttentionSnoozeInput, AttentionSnoozeResult, ConnectionStatus, CsvInput, CsvResult, CurrencyReport, DescriptionFormulaBlock, Expense, ExpenseInput, ExpenseUpdate, GoalInput, GoalUpdate, LabelCostsResponse, ListingFormulas, ListingFormulasUpdate, MarketplaceCloudResult, MarketplaceCloudSessions, MileageAmount, MileageInput, OfferLogResponse, PlaidExchange, PlaidLinkToken, PlaidStatus, PreferredName, PreferredNameInput, DraftHoldInput, DraftScheduleInput, ReadyToListInput } from "./contract.gen";
import type { SellerEmailPreferences, SellerEmailPreview, SellerEmailPreviewInput, SellerEmailSettings, SellerEmailTestResult } from "./contract.gen";
import type { SellerPushDeviceInput, SellerPushDeviceResult, SellerPushPreferences, SellerPushSettings, SellerPushTestResult } from "./contract.gen";
import { ApiRequestError, currentHostedSession, retryAfterMs, studioFetch, studioUpload, hasHostedApiSession } from "./transport";
import { trackPhotoUpload } from "../photoUploads";
import type { ListingTemplate, TemplateSource, TemplateSave, TemplateDraft, TemplateApply, TemplateReview, TemplateApproval } from "./listingTemplates";
import type { CopyPreview, CopyListingRequest, BatchCopyPreviewRow } from "./listingCopy";
import type {
  BundleComponentsUpdateInput,
  BundleCreateInput,
  BundleCreateResponse,
  BundlePreviewResponse,
  BundleView,
} from "./bundles";
import type { ListingVideo, ListingVideoLibrary, MarketplaceMediaRules } from "./listingVideos";
import type { BulkEdits, BulkReviewRow, BulkReviewToken, BulkEditResult } from "./bulkEdit";
import type {
  GenerationComps, ListingWarnings, MarketplaceTextResult, PricingRules, PricingRulesUpdate, RuleMarketplace, ShippingPresetInput,
  ShippingPresets, TextMode, TransformedListing,
} from "./listingRules";
import type { BulkDeleteResult, BulkDeleteRow } from "./bulkDelete";
import type { LabelColor } from "../labelColors";
import type { BulkMarketplaceAction, BulkMarketplacePerform, BulkMarketplacePreview, BulkMarketplaceResult } from "./bulkMarketplace";
import { salesLedgerParams, salesOverviewParams, type FinancialSave, type ReturnInput, type SaleReturn, type SalesOverview, type SalesLedgerFilters, type SalesLedgerPage, type SalesLedgerRow } from "./salesLedger";
import type { OrderRecoveryRequest, OrderRecoveryResult } from "./orderRecovery";
import type { TaxReport } from "./taxReport";
import type {
  Promotion, PromotionActivity, PromotionAutomation, PromotionAutomationBody, PromotionAutomations, PromotionCoverage, PromotionFloor,
  PromotionHistory, PromotionMarketplace, PromotionPreview, PromotionPreviewRequest, PromotionResult,
} from "./promotions";
import type {
  BackupSnapshot,
  BackupsStatus,
  ChoiceList,
  Conversation,
  ConversationInput,
  ConversationSummary,
  DatabaseReport,
  DeleteConversationResult,
  EditFlagResult,
  EditFlagsInput,
  FavoriteInput,
  FavoriteResult,
  Job,
  ErrorDetail,
  HTTPValidationError,
  ListingData,
  ListingSave,
  ListingNames,
  ChatAttachmentUpload,
  ListingProviderId,
  AIKeyModels,
  AIKeyProvider,
  KeyProviderId,
  ModelFavorite,
  ManagedUsage,
  ProviderUsageLimits,
  SubscriptionSummary,
  PhotoProviderChoice,
  ListingDocument,
  ListingRevision,
  ListingSaveResult,
  ListingSheetResponse,
  ConversationActivity,
  MarkdownApplyResult,
  MarkdownDropRequest,
  MarkdownPreviewRow,
  Message,
  OkResponse,
  ListingPhoto,
  PhotoEdits,
  PhotoStudioRequest,
  PhotoStudioResult,
  PhotoroomKeyStatus,
  StudioOptions,
  PhotoUploadResult,
  PriceDropApplyResult,
  PriceDropCompsSource,
  PriceDropPreview,
  ProviderStatus,
  ProviderTestResult,
  StudioErrorLogEntry,
  ChatGPTPendingLogin,
  RevisionRestoreResult,
  ListingValidation,
  SimilarItems,
  SimilarMerge,
  MarketplaceForm,
  EtsyNotAllowedResponse,
  AnalyticsRange,
  InventoryAnalytics,
  MeasurementReadResult,
  SizeTagReadResult,
  StockLocations,
} from "./types";
import { readSse } from "./sse";
import { AssistantRefused, type AssistantMemory, type AssistantMessage, type AssistantStreamHandlers, type AssistantThread } from "./assistant";
import type {
  Automation, AutomationApproval, AutomationBody, AutomationDraft, AutomationHistory, AutomationPreview, AutomationRun,
  BulkApprovalResult,
  AutoRelistLog, AutoRelistMarketplace, AutoRelistRule, AutoRelistRuleBody, BulkScheduleResult,
  DraftScheduleCadence, DraftScheduleCadenceBody, DraftScheduleState,
  RelistGap, RelistRefresh, RelistScheduleCadence, RelistScheduleCadenceBody, ScheduledPublishLog, ScheduledRelistItem,
} from "./automations";
import type {
  AgentConnectionStatus,
  AgentConnectionTest,
  McpAccessToken,
  McpConnection,
  McpConnectionRevoked,
  McpTokenCreateResponse,
  McpTokenPermissions,
} from "./agentConnection";
import { browserTimeZone, type AttentionKind, type HomeMutationResponse, type HomeSummaryResponse } from "./home";
import type {
  DirectConnectionsStatus, DirectMarketplace, MarketplaceSale, MarketplaceSaleState, SaleDetectionStatus,
  SaleSyncOutcome, SaleTrackerResponse, StillListedResponse,
} from "./directConnections";
import type { DelistMarketplace, MarketplaceHistoryResponse, MarketplaceListings, MarketplaceMark, SalesCheck, SellerSale, SellerSaleResult } from "./marketplaceListings";
import type { ListingReadiness, NativeDraft, NativeDrafts, NativeMarketplace, NativePreflight } from "./nativeMarketplaces";
import type { CloudConnectTokenResponse, ExtensionSessionConnect, ExtensionSessionMarket, ExtensionSessions } from "./marketplaceSessions";
import type { EbayOffer, EbayOfferSelection, EbayOffersStatus, EbayWaterfallStep } from "./ebayOffers";
import type { EbayListing, EbayPageData, EbayPayload, EbayResult, EbayReview } from "./ebay";
import type { ChromeImportMarketplace, ImportMarketplace, ImportReview, MarketplaceImportHeld, MarketplaceImportPage, MarketplaceImportResult } from "./inventoryImport";
import type { EtsyListing, EtsyListingState, EtsyOrders, EtsyOrderStatus, EtsyPage, EtsyShop } from "./etsy";
import { mapWithConcurrency } from "../lib/concurrency";

const BASE = "/api";
const seg = (value: string) => encodeURIComponent(value);

/** The contract's error answers (ErrorDetail, and FastAPI's HTTPValidationError for a 422), or
 * another route's own detail object. */
type ErrorBody = ErrorDetail | HTTPValidationError | { detail?: unknown; message?: unknown } | null | undefined;
type ErrorItem = { msg?: string; message?: string } | string | null | undefined;

export function errorMessage(body: ErrorBody, fallback: string): string {
  const detail: unknown = body?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item: ErrorItem) => (typeof item === "string" ? item : item?.msg || item?.message || ""))
      .filter(Boolean);
    if (messages.length) return messages.join("; ");
  }
  if (detail && typeof detail === "object") {
    const record = detail as { message?: unknown; errors?: unknown };
    if (typeof record.message === "string" && record.message.trim()) return record.message;
    if (Array.isArray(record.errors)) {
      const messages = record.errors
        .map((item: ErrorItem) => (typeof item === "string" ? item : item?.message || item?.msg))
        .filter(Boolean);
      if (messages.length) return messages.join("; ");
    }
  }
  const message = body && "message" in body ? body.message : undefined;
  if (typeof message === "string" && message.trim()) return message;
  return fallback;
}

/** What a plain read accepts: React Query's signal, so a cancelled query stops its request. */
export interface ReadOptions { signal?: AbortSignal }

export interface ListingQualityConsent { enabled: boolean }

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  if (!options) return read<T>(path);
  return rawRequest<T>(path, options);
}

const sendJson = <T>(method: "POST" | "PUT" | "PATCH" | "DELETE", path: string, body?: unknown, options?: RequestInit) =>
  request<T>(path, { method, ...(body !== undefined ? { body: JSON.stringify(body) } : {}), ...options });
const postJson = <T>(path: string, body?: unknown, options?: RequestInit) => sendJson<T>("POST", path, body, options);
const putJson = <T>(path: string, body?: unknown, options?: RequestInit) => sendJson<T>("PUT", path, body, options);
const patchJson = <T>(path: string, body?: unknown, options?: RequestInit) => sendJson<T>("PATCH", path, body, options);
const del = <T>(path: string, body?: unknown, options?: RequestInit) => sendJson<T>("DELETE", path, body, options);

/** A GET that may share a running listing-screen read; `signal` aborts only this caller's wait. */
function read<T>(path: string, options?: ReadOptions): Promise<T> {
  return listingScreenRead<T>(path, (readPath, signal) => rawRequest(readPath, signal ? { signal } : undefined), options?.signal);
}

/** What a proxy answers while the server behind it is down or restarting, such as during a deploy. */
const UNAVAILABLE_STATUSES = new Set([502, 503, 504]);

const uncacheableChoiceLists = new WeakSet<ChoiceList>();

/** True when the choice-list payload matched the version the client asked for. */
export function isChoiceListCacheable(data: ChoiceList): boolean {
  return !uncacheableChoiceLists.has(data);
}

async function fetchChoiceList(name: string, version: string, options?: ReadOptions): Promise<ChoiceList> {
  const path = `/catalog/choice-lists/${encodeURIComponent(name)}?v=${encodeURIComponent(version)}`;
  let res: Response;
  try {
    res = await studioFetch(`${BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      signal: options?.signal,
    });
  } catch (error) {
    if (error instanceof TypeError) throw new ApiRequestError(error.message, 0, true);
    throw error;
  }
  if (!res.ok) {
    const parsed = await res.json().catch(() => null);
    const explained = errorMessage(parsed, "").trim().length > 0;
    const body = parsed ?? { detail: res.statusText };
    const retryable = UNAVAILABLE_STATUSES.has(res.status) && !(res.status === 502 && explained);
    throw new ApiRequestError(
      errorMessage(body, `Request failed: ${res.status}`),
      res.status,
      retryable,
      retryAfterMs(res.headers.get("Retry-After")),
      res.headers.get("X-Anteroom-Reason"),
    );
  }
  const data = (await res.json()) as ChoiceList;
  const serverVersion = res.headers.get("X-Choice-List-Version");
  const cacheControl = res.headers.get("Cache-Control") ?? "";
  const versionMatched = serverVersion !== null
    ? serverVersion === version
    : cacheControl.toLowerCase().includes("immutable");
  if (!versionMatched && data && typeof data === "object") {
    uncacheableChoiceLists.add(data);
  }
  return data;
}

async function rawRequest<T>(path: string, options?: RequestInit): Promise<T> {
  const isRead = (options?.method ?? "GET").toUpperCase() === "GET";
  let res: Response;
  try {
    res = await studioFetch(`${BASE}${path}`, {
      headers: { "Content-Type": "application/json", ...options?.headers },
      ...options,
    });
  } catch (error) {
    // fetch rejects with a TypeError when the connection fails or drops
    // (Safari: "Load failed"; Chrome: "Failed to fetch"). Reads wrap it as a
    // retryable ApiRequestError; writes keep TypeError so callers never auto-retry.
    if (isRead && error instanceof TypeError) {
      throw new ApiRequestError(
        "Could not reach the server. Check your connection and try again.",
        0,
        true,
      );
    }
    throw error;
  }
  if (!res.ok) {
    const parsed = await res.json().catch(() => null);
    const explained = errorMessage(parsed, "").trim().length > 0;
    const body = parsed ?? { detail: res.statusText };
    const retryable = isRead && UNAVAILABLE_STATUSES.has(res.status) && !(res.status === 502 && explained);
    throw new ApiRequestError(
      errorMessage(body, `Request failed: ${res.status}`),
      res.status,
      retryable,
      retryAfterMs(res.headers.get("Retry-After")),
      res.headers.get("X-Anteroom-Reason"),
    );
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

async function requestWithTimeout<T>(
  path: string,
  options: RequestInit,
  timeoutMessage: string,
  timeoutMs = 30000,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await request<T>(path, { ...options, signal: controller.signal });
  } catch (error) {
    if (controller.signal.aborted) {
      const failure = new Error(timeoutMessage);
      // Route shape only: never send listing IDs, request bodies or query values.
      const action = path.endsWith("/reset") ? "reset"
        : path.endsWith("/price-drop") ? "price confirmation" : "batch price confirmation";
      reportError("mutation", new Error(`${action} timed out after ${timeoutMs}ms. The server may still complete the save.`));
      throw failure;
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export interface PublishedVersion {
  tag: string;
  version: string;
  short_sha: string;
  title: string;
  published_at: string | null;
  url: string | null;
  installed: boolean;
}

export interface PublishedVersions {
  packaged: boolean;
  versions: PublishedVersion[];
  error: string | null;
}

export type { DescriptionFormulaBlock };

export type VersionPlan = {
  tag: string;
  version: string | null;
  title: string | null;
} & (
  | { action: "keep" }
  | { action: "blocked"; reason: string }
  | { action: "restore"; snapshot: { name: string; taken_at: string; reason: string; size_bytes: number } }
);

async function followAssistant(
  path: string,
  body: string | undefined,
  handlers: AssistantStreamHandlers,
  signal?: AbortSignal,
): Promise<{ error: string }> {
  const res = await studioFetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body,
    cache: "no-store",
    signal,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    throw new AssistantRefused(errorMessage(detail, `Request failed: ${res.status}`));
  }
  let error = "";
  await readSse(res, (event, data) => {
    if (event === "error") error = data;
    else handlers.onEvent(event, data);
  });
  return { error };
}

const MAX_UPLOAD_BUSY_RETRIES = 6;
const DEFAULT_UPLOAD_RETRY_MS = 5000;
const MAX_UPLOAD_RETRY_MS = 15000;

type UploadGateWaiter = {
  signal?: AbortSignal;
  admit: () => void;
  cleanup: () => void;
};

let hostedUploadInFlight = false;
const hostedUploadWaiters: UploadGateWaiter[] = [];

function releaseHostedUploadGate(): void {
  while (hostedUploadWaiters.length > 0) {
    const next = hostedUploadWaiters.shift()!;
    next.cleanup();
    if (next.signal?.aborted) continue;
    next.admit();
    return;
  }
  hostedUploadInFlight = false;
}

/**
 * Pace only the upload-body transmission phase on hosted sessions (where
 * `UploadSlots` admits one upload at a time per seller and releases it before
 * slow vision inference). Once the body finishes transmitting, the slot is
 * released immediately so the next item uploads while this item's model read
 * runs concurrently.
 */
function acquireHostedUploadGate(signal?: AbortSignal): Promise<() => void> {
  if (signal?.aborted) {
    return Promise.reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
  }
  let released = false;
  const release = () => {
    if (released) return;
    released = true;
    releaseHostedUploadGate();
  };
  if (!hostedUploadInFlight) {
    hostedUploadInFlight = true;
    return Promise.resolve(release);
  }
  return new Promise<() => void>((resolve, reject) => {
    const onAbort = () => {
      const index = hostedUploadWaiters.indexOf(waiter);
      if (index !== -1) hostedUploadWaiters.splice(index, 1);
      reject(signal!.reason ?? new DOMException("Aborted", "AbortError"));
    };
    const cleanup = () => signal?.removeEventListener("abort", onAbort);
    const waiter: UploadGateWaiter = {
      signal,
      admit: () => resolve(release),
      cleanup,
    };
    signal?.addEventListener("abort", onAbort, { once: true });
    hostedUploadWaiters.push(waiter);
  });
}

/**
 * Only retry hosted `UploadSlots` contention (per-seller 429 "still uploading" or
 * global 503 "uploads are busy" with `Retry-After`), never rate-limiter 429s or
 * unexplained proxy 503s (which use the single restart retry below).
 */
function isUploadSlotBusy(status: number, detail: string, retryAfter: number | null): boolean {
  if (status === 429) return /\bstill uploading\b/i.test(detail);
  if (status === 503) return retryAfter !== null && /\buploads are busy\b/i.test(detail);
  return false;
}

/**
 * Post photos not saved yet for a model to read. A read can take minutes, so a
 * deploy or restart can cut it off; that is tried once more. On hosted sessions,
 * uploads are paced one body at a time while model reads overlap concurrently,
 * and upload-slot busy responses wait `Retry-After` and retry a few times. Other
 * errors the server explains (a model that failed, or a rate limit) fail fast.
 */
async function readPhotos<T>(path: string, form: FormData, button: string, signal?: AbortSignal): Promise<T> {
  const session = currentHostedSession();
  const assertSameSession = () => {
    if (currentHostedSession() !== session) {
      throw new Error("Your account changed. Open the request again.");
    }
  };
  let restartAttempts = 0;
  let busyAttempts = 0;
  for (;;) {
    if (signal?.aborted) throw signal.reason ?? new DOMException("Aborted", "AbortError");
    assertSameSession();
    let response: Response;
    try {
      if (session) {
        const releaseUpload = await acquireHostedUploadGate(signal);
        try {
          assertSameSession();
          response = await studioUpload(`${BASE}${path}`, form, { signal, session, onUploadComplete: releaseUpload });
        } finally {
          releaseUpload();
        }
      } else {
        response = await studioFetch(`${BASE}${path}`, { method: "POST", body: form, signal });
      }
    } catch (error) {
      if (signal?.aborted) throw error;
      if (currentHostedSession() !== session) throw error;
      if (error instanceof TypeError && restartAttempts === 0) {
        restartAttempts += 1;
        continue;
      }
      throw error;
    }
    const data = await response.json().catch(() => null);
    if (response.ok) return data as T;
    const detail = typeof data?.detail === "string" ? data.detail.trim() : "";
    const retryAfter = retryAfterMs(response.headers.get("Retry-After"));
    if (isUploadSlotBusy(response.status, detail, retryAfter)) {
      if (busyAttempts < MAX_UPLOAD_BUSY_RETRIES) {
        busyAttempts += 1;
        const waitMs = Math.min(MAX_UPLOAD_RETRY_MS, retryAfter ?? DEFAULT_UPLOAD_RETRY_MS);
        await sleepAbortable(waitMs, signal);
        continue;
      }
      throw new Error(errorMessage(data, `Reading failed: ${response.status}`));
    }
    if (!detail && response.status >= 500) {
      if (restartAttempts === 0) {
        restartAttempts += 1;
        continue;
      }
      throw new Error(`The server restarted while reading. Press ${button} again.`);
    }
    throw new Error(errorMessage(data, `Reading failed: ${response.status}`));
  }
}

function sleepAbortable(ms: number, signal?: AbortSignal): Promise<void> {
  if (!signal) return new Promise((resolve) => setTimeout(resolve, ms));
  if (signal.aborted) return Promise.reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Rebuild and fence one marketplace's saved form definition. This write is
 * idempotent and revision-fenced, so a dropped mobile connection (`TypeError:
 * Load failed`) or unexplained 502/503/504 from a proxy is retried once.
 * Explained refusals (409 revision conflict, 404, or marketplace 502) fail fast.
 */
async function refreshMarketplaceForm(
  convId: string,
  marketplace: string,
  revisionId: string,
  options?: ReadOptions,
): Promise<FormRefreshResult> {
  const path = `/conversations/${seg(convId)}/native-marketplaces/${seg(marketplace)}/form/refresh`;
  const input: FormRefreshInput = { revision_id: revisionId };
  for (let attempt = 1; ; attempt++) {
    let response: Response;
    try {
      response = await studioFetch(`${BASE}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input),
        signal: options?.signal,
      });
      if (response.ok) return await response.json();
    } catch (error) {
      if (options?.signal?.aborted) throw error;
      if (error instanceof TypeError) {
        if (attempt === 1) {
          await sleepAbortable(400, options?.signal);
          continue;
        }
        throw new Error("Could not reach the server to reload fields. Check your connection and try again.");
      }
      throw error;
    }
    const body = await response.json().catch(() => null);
    const explained = typeof body?.detail === "string" && body.detail.trim();
    if (!explained && UNAVAILABLE_STATUSES.has(response.status) && attempt === 1) {
      await sleepAbortable(400, options?.signal);
      continue;
    }
    throw new ApiRequestError(
      errorMessage(body ?? { detail: response.statusText }, `Request failed: ${response.status}`),
      response.status,
      false,
      retryAfterMs(response.headers.get("Retry-After")),
      response.headers.get("X-Anteroom-Reason"),
    );
  }
}

const MAX_HOSTED_PHOTO_UPLOADS = 4;
let hostedPhotoUploadsInFlight = 0;
const hostedPhotoUploadWaiters: Array<() => void> = [];

/** Bound all hosted photo uploads across concurrent folders to one seller's batch. */
async function withHostedPhotoUploadSlot<T>(work: () => Promise<T>): Promise<T> {
  if (hostedPhotoUploadsInFlight < MAX_HOSTED_PHOTO_UPLOADS) {
    hostedPhotoUploadsInFlight += 1;
  } else {
    await new Promise<void>((resolve) => hostedPhotoUploadWaiters.push(resolve));
  }
  try {
    return await work();
  } finally {
    const next = hostedPhotoUploadWaiters.shift();
    if (next) next();
    else hostedPhotoUploadsInFlight -= 1;
  }
}

const HOSTED_PHOTO_UPLOAD_TIMEOUT_MS = 120_000;

async function postHostedPhoto(convId: string, file: File, marketplace?: string): Promise<Response> {
  const query = marketplace ? `?marketplace=${encodeURIComponent(marketplace)}` : "";
  const url = `${BASE}/drafts/${encodeURIComponent(convId)}/photos${query}`;
  const session = currentHostedSession();
  for (let busyAttempts = 0; ; busyAttempts += 1) {
    if (currentHostedSession() !== session) throw new Error("Your account changed. Open the request again.");
    const response = await withHostedPhotoUploadSlot(async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), HOSTED_PHOTO_UPLOAD_TIMEOUT_MS);
      try {
        return await studioFetch(url, { method: "POST", body: file, signal: controller.signal });
      } finally {
        clearTimeout(timer);
      }
    });
    if (response.ok) return response;
    const data = await response.clone().json().catch(() => null);
    const detail = typeof data?.detail === "string" ? data.detail.trim() : "";
    const retryAfter = retryAfterMs(response.headers.get("Retry-After"));
    if (isUploadSlotBusy(response.status, detail, retryAfter) && busyAttempts < MAX_UPLOAD_BUSY_RETRIES) {
      await sleepAbortable(Math.min(MAX_UPLOAD_RETRY_MS, retryAfter ?? DEFAULT_UPLOAD_RETRY_MS));
      continue;
    }
    return response;
  }
}

export type GenerationRating = {
  rating: "up" | "down";
  issues: string[];
  note: string;
};

export type SellerCountry = "US" | "CA" | "GB" | "AU";
type SellerRegion = { country: SellerCountry; currency: string; ebay_marketplace: string; poshmark_domain: string | null; marketplaces: string[] };

export const api = {
  sellerEmail: {
    settings: (signal: AbortSignal) => read<SellerEmailSettings>("/settings/email-alerts", { signal }),
    save: (preferences: SellerEmailPreferences) => putJson<SellerEmailSettings>("/settings/email-alerts", preferences),
    preview: (body: SellerEmailPreviewInput, signal: AbortSignal) => postJson<SellerEmailPreview>("/settings/email-alerts/preview", body, { signal: signal }),
    sendTest: (body: SellerEmailPreviewInput) => postJson<SellerEmailTestResult>("/settings/email-alerts/test", body),
  },
  sellerPush: {
    settings: (signal: AbortSignal) => read<SellerPushSettings>("/settings/push-notifications", { signal }),
    save: (preferences: SellerPushPreferences) => putJson<SellerPushSettings>("/settings/push-notifications", preferences),
    registerDevice: (body: SellerPushDeviceInput) => postJson<SellerPushDeviceResult>("/settings/push-notifications/devices", body),
    unregisterDevice: (body: SellerPushDeviceInput) => del<SellerPushDeviceResult>("/settings/push-notifications/devices", body),
    sendTest: () => postJson<SellerPushTestResult>("/settings/push-notifications/test"),
  },
  plaid: {
    status: (signal: AbortSignal) => read<PlaidStatus>("/business-expenses/plaid/status", { signal }),
    linkToken: (connectionId?: string) => postJson<PlaidLinkToken>(`/business-expenses/plaid/link-token${connectionId ? `?connection_id=${seg(connectionId)}` : ""}`),
    exchange: (body: PlaidExchange) => postJson<ConnectionStatus>("/business-expenses/plaid/exchange", body),
    sync: (id: string) => postJson<ConnectionStatus>(`/business-expenses/plaid/connections/${seg(id)}/sync`),
    disconnect: (id: string) => del<void>(`/business-expenses/plaid/connections/${seg(id)}`),
  },
  businessExpenses: {
    list: (params: string, signal: AbortSignal) => read<Expense[]>(`/business-expenses?${params}`, { signal }),
    labelCosts: (signal?: AbortSignal) => read<LabelCostsResponse>("/business-expenses/label-costs", { signal }),
    report: (params: string, signal: AbortSignal) => read<CurrencyReport[]>(`/business-expenses/profit-and-loss?${params}`, { signal }),
    taxReport: (params: string, signal: AbortSignal) => read<TaxReport>(`/business-expenses/tax-report?${params}`, { signal }),
    create: (body: ExpenseInput) => postJson<Expense>("/business-expenses", body),
    update: (id: string, body: ExpenseUpdate) => putJson<Expense>(`/business-expenses/${seg(id)}`, body),
    remove: ({ id, revision }: Pick<Expense, "id" | "revision">) => del<void>(`/business-expenses/${seg(id)}?expected_revision=${revision}`),
    mileage: (body: MileageInput) => postJson<MileageAmount>("/business-expenses/mileage", body),
    import: (body: CsvInput, preview: boolean) => postJson<CsvResult>(preview ? "/business-expenses/import/preview" : "/business-expenses/import", body),
  },
  marketplaceMedia: {
    rules: () => request<MarketplaceMediaRules>("/marketplace-media"),
  },
  listingVideos: {
    list: (convId: string) => request<ListingVideoLibrary>(`/conversations/${seg(convId)}/videos`),
    delete: (convId: string, videoId: string) => del<OkResponse>(`/conversations/${seg(convId)}/videos/${seg(videoId)}`),
    /** On the web: a short-lived address to play a video from the seller's private storage. */
    link: (videoId: string, signal?: AbortSignal) =>
      request<{ url: string; expires_in: number }>(`/videos/${seg(videoId)}/link`, { signal }),
    upload: async (convId: string, file: File): Promise<ListingVideo> => {
      const form = new FormData();
      form.append("file", file);
      const response = await studioFetch(`${BASE}/conversations/${seg(convId)}/videos`, { method: "POST", body: form });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "The video could not be uploaded.");
      return data;
    },
  },
  backups: {
    list: () => request<BackupsStatus>("/backups"),
    create: () => postJson<{ ok: boolean; snapshot: BackupSnapshot }>("/backups"),
    setFolder: (folder: string | null) =>
      putJson<{ ok: boolean; folder: string | null }>("/backups/folder", { folder }),
  },
  catalog: {
    choiceList: (name: string, version: string, options?: ReadOptions) =>
      fetchChoiceList(name, version, options),
    dropdownOptions: () =>
      request<{ forms: Record<string, Record<string, string[]>> }>("/catalog/dropdown-options"),
    searchCategories: (q: string, marketplace: string) =>
      request<{ results: { kind: string; marketplace: string; id: string; path: string; label: string }[] }>(
        `/catalog/search?${new URLSearchParams({ q, marketplace, kind: "category", top_k: "50" })}`),
    categories: (marketplace: string) =>
      request<{ coverage: string; complete: boolean; nodes: {
        id?: string; parent_id?: string; path: string; label: string; is_leaf?: boolean; has_children?: boolean;
      }[] }>(`/catalog/categories?marketplace=${seg(marketplace)}`),
  },
  chromeImport: {
    importCandidates: (marketplace: ChromeImportMarketplace, cursor: string | null) =>
      request<MarketplaceImportPage>(`/chrome-import/${seg(marketplace)}/active${cursor ? `?cursor=${seg(cursor)}` : ""}`),
    importListing: (marketplace: ChromeImportMarketplace, listing: string, linkConversationId?: string) =>
      postJson<MarketplaceImportResult>(`/chrome-import/${seg(marketplace)}`, { listing, ...(linkConversationId ? { link_conversation_id: linkConversationId } : {}) }),
    /** Import all: a listing that looks like an existing item is left for the seller, not imported. */
    importNew: (marketplace: ChromeImportMarketplace, listing: string, account?: string) =>
      postJson<MarketplaceImportResult | MarketplaceImportHeld>(`/chrome-import/${seg(marketplace)}`, { listing, unless_matched: true, ...(account ? { account } : {}) }),
  },
  importReviews: {
    list: (marketplace: ImportMarketplace) => request<{ reviews: ImportReview[] }>(`/import-reviews?marketplace=${marketplace}`),
    /** The listing and the suggested item are different products: stop suggesting that item for it. */
    notAMatch: (id: string) => postJson<{ id: string; decision: "not_match" }>(`/import-reviews/${seg(id)}/not-a-match`),
  },
  etsy: {
    importCandidates: (page: number) => request<MarketplaceImportPage>(`/etsy/import/active?page=${page}`),
    importListing: (listingId: string, linkConversationId?: string) => postJson<MarketplaceImportResult>("/etsy/import", { listing_id: listingId, ...(linkConversationId ? { link_conversation_id: linkConversationId } : {}) }),
    /** Import all: a listing that looks like an existing item is left for the seller, not imported. */
    importNew: (listingId: string) => postJson<MarketplaceImportResult | MarketplaceImportHeld>("/etsy/import", { listing_id: listingId, unless_matched: true }),
    notAllowed: () => request<EtsyNotAllowedResponse>("/etsy/not-allowed"),
    shop: () => request<EtsyShop>("/etsy/shop"),
    orders: (params: { start: string; end: string; offset: number; status: EtsyOrderStatus }) =>
      request<EtsyOrders>(`/etsy/orders?${new URLSearchParams({ ...params, offset: String(params.offset) })}`),
    listings: (state: EtsyListingState, offset: number) =>
      request<EtsyPage<EtsyListing>>(`/etsy/listings?${new URLSearchParams({ state, offset: String(offset) })}`),
    listingProfiles: () => request<{
      shipping: { id: string; title: string; is_calculated: boolean }[];
      processing: { id: string; title: string }[];
      returns: { id: string; title: string }[];
    }>("/etsy/listing-profiles"),
    listingDefaults: () => request<{ shipping_profile_id?: string; readiness_state_id?: string; return_policy_id?: string }>("/etsy/listing-defaults"),
    setListingDefaults: (shippingProfileId: string, readinessStateId: string, returnPolicyId: string) =>
      putJson<{ shipping_profile_id?: string; readiness_state_id?: string; return_policy_id?: string }>("/etsy/listing-defaults", {
          shipping_profile_id: shippingProfileId, readiness_state_id: readinessStateId, return_policy_id: returnPolicyId,
        }),
  },
  analytics: {
    offers: (filters: { start: string; end: string; timezone: string }) =>
      request<import("./contract.gen").OfferAnalyticsResponse>(`/analytics/offers?${new URLSearchParams(filters)}`),
    offerLog: (before?: string | null) =>
      request<OfferLogResponse>(`/analytics/offers/log${before ? `?${new URLSearchParams({ before })}` : ""}`),
    get: (range: AnalyticsRange, custom?: { start: string; end: string }, timezone = browserTimeZone()) => {
      const params = new URLSearchParams({ range, timezone });
      if (custom) {
        params.set("start", custom.start);
        params.set("end", custom.end);
      }
      return request<InventoryAnalytics>(`/analytics?${params}`);
    },
    /** Sales figures, weekly sales and sales by marketplace for the Sales records filters. */
    overview: (filters: { start: string | null; end: string; marketplace?: string; timezone?: string }) =>
      request<SalesOverview>(`/analytics/overview?${salesOverviewParams(filters)}`),
  },
  measurements: {
    /** Suggest measurements from an item's yardstick photos. Nothing is saved. */
    read: (
      files: File[],
      garment: string,
      signal?: AbortSignal,
      context?: { size?: string; title?: string; category?: string },
    ): Promise<MeasurementReadResult> => {
      const form = new FormData();
      files.forEach((file) => form.append("files", file));
      form.append("garment", garment);
      for (const [key, value] of Object.entries(context ?? {})) {
        if (value?.trim()) form.append(key, value.trim());
      }
      return readPhotos<MeasurementReadResult>("/measurements/read", form, "Read measurements", signal);
    },
    /** The same, from a saved listing's photos. */
    readSaved: (convId: string, garment: string) =>
      postJson<MeasurementReadResult>(`/conversations/${seg(convId)}/measurements/read`, { garment }),
  },
  sizeTags: {
    /** Suggest an item's clothing size from the size tag in its photos. Nothing is saved. */
    read: (files: File[], signal?: AbortSignal): Promise<SizeTagReadResult> => {
      const form = new FormData();
      files.forEach((file) => form.append("files", file));
      return readPhotos<SizeTagReadResult>("/size-tags/read", form, "Read size tags", signal);
    },
    /** The same, from a saved listing's photos. */
    readSaved: (convId: string) =>
      postJson<SizeTagReadResult>(`/conversations/${seg(convId)}/size-tags/read`),
  },
  assistant: {
    threads: (options?: ReadOptions) => read<AssistantThread[]>("/assistant/threads", options),
    createThread: () => postJson<AssistantThread>("/assistant/threads"),
    deleteThread: (id: string) => del<{ ok: boolean }>(`/assistant/threads/${seg(id)}`),
    messages: (threadId?: string, options?: ReadOptions) =>
      read<AssistantMessage[]>(`/assistant/messages${threadId ? `?thread_id=${seg(threadId)}` : ""}`, options),
    /** What the seller told the assistant about how they run the shop. */
    note: () => request<{ note: string }>("/assistant/note"),
    saveNote: (note: string) => putJson<{ note: string }>("/assistant/note", { note }),
    /** What the seller asked to be called; the home screen greets them by it. */
    name: () => request<PreferredName>("/assistant/name"),
    saveName: (name: string) =>
      putJson<PreferredName>("/assistant/name", { name } satisfies PreferredNameInput),
    /** Facts the assistant learned in chat and keeps after a conversation is cleared. */
    memory: () => request<{ memories: AssistantMemory[] }>("/assistant/memory"),
    forget: (id: string) =>
      del<{ memories: AssistantMemory[] }>(`/assistant/memory/${seg(id)}`),
    /**
     * Ask, and follow the answer. Studio keeps writing it if this connection
     * drops; `resume` picks it back up. Resolves with the assistant's own
     * error, if it reported one.
     */
    ask: (
      text: string,
      handlers: AssistantStreamHandlers,
      signal?: AbortSignal,
      attachments: ChatAttachmentUpload[] = [],
      threadId?: string,
    ) =>
      followAssistant(
        "/assistant/messages",
        JSON.stringify({ text, ...(attachments.length ? { attachments } : {}), ...(threadId ? { thread_id: threadId } : {}) }),
        handlers,
        signal,
      ),
    /** Follow the answer in progress from its start; ends at once when there is none, or when it belongs to another thread. */
    resume: (handlers: AssistantStreamHandlers, signal?: AbortSignal, threadId?: string) =>
      followAssistant(
        `/assistant/messages/resume${threadId ? `?thread_id=${seg(threadId)}` : ""}`,
        undefined,
        handlers,
        signal,
      ),
    /** Answer the thread's last question again, when nothing answered it (an interrupted or failed answer). */
    retry: (handlers: AssistantStreamHandlers, signal: AbortSignal | undefined, threadId: string) =>
      followAssistant(
        `/assistant/messages/retry?thread_id=${seg(threadId)}`,
        undefined,
        handlers,
        signal,
      ),
    /** Stop the answer in progress; what it had written is kept. */
    stop: () => postJson<{ ok: boolean }>("/assistant/messages/stop"),
    /** Write the changes an answer proposed. Resolves with the answer and what became of each listing. */
    applyChanges: (messageId: string) =>
      postJson<AssistantMessage>(`/assistant/messages/${seg(messageId)}/changes/apply`),
    dismissChanges: (messageId: string) =>
      postJson<AssistantMessage>(`/assistant/messages/${seg(messageId)}/changes/dismiss`),
    /** Save the automation an answer drafted. It does not run until its schedule is due, or you run it. */
    confirmAutomation: (messageId: string) =>
      postJson<AssistantMessage>(`/assistant/messages/${seg(messageId)}/automation/confirm`),
    dismissAutomation: (messageId: string) =>
      postJson<AssistantMessage>(`/assistant/messages/${seg(messageId)}/automation/dismiss`),
  },
  automations: {
    list: () => request<Automation[]>("/automations"),
    draft: (prompt: string, timezone?: string) =>
      postJson<AutomationDraft>("/automations/draft", { prompt, timezone }),
    preview: (body: AutomationBody) =>
      postJson<AutomationPreview>("/automations/preview", body),
    create: (body: AutomationBody) =>
      postJson<Automation>("/automations", body),
    update: (id: string, body: AutomationBody) =>
      patchJson<Automation>(`/automations/${seg(id)}`, body),
    pause: (id: string) => postJson<Automation>(`/automations/${seg(id)}/pause`),
    resume: (id: string) => postJson<Automation>(`/automations/${seg(id)}/resume`),
    remove: (id: string) => del<{ ok: boolean; id: string }>(`/automations/${seg(id)}`),
    run: (id: string, dryRun = false) =>
      postJson<AutomationRun>(`/automations/${seg(id)}/run`, { dry_run: dryRun }),
    history: (id: string) => request<AutomationHistory>(`/automations/${seg(id)}/history`),
    approvals: () => request<AutomationApproval[]>("/automations/approvals"),
    approve: (row: AutomationApproval) =>
      postJson<AutomationApproval>(`/automations/approvals/${seg(row.id)}/approve`, { confirm: true, action: row.action, marketplaces: row.marketplaces, revision_id: row.revision_id, review_token: row.review_token }),
    dismiss: (row: AutomationApproval) =>
      postJson<AutomationApproval>(`/automations/approvals/${seg(row.id)}/dismiss`),
    bulkDismiss: (rows: AutomationApproval[]) =>
      postJson<{ results: AutomationApproval[] }>("/automations/approvals/bulk-dismiss", { approval_ids: rows.map((row) => row.id), confirm: true }),
    bulkApprove: (rows: AutomationApproval[]) =>
      postJson<{ results: BulkApprovalResult[] }>("/automations/approvals/bulk-approve", {
        confirm: true,
        items: rows.map((row) => ({
          approval_id: row.id,
          action: row.action,
          marketplaces: row.marketplaces,
          revision_id: row.revision_id,
          review_token: row.review_token,
        })),
      }),
    scheduledDrafts: (options?: ReadOptions) => read<{ drafts: DraftScheduleState[] }>("/automations/scheduled-drafts", options).then((r) => r.drafts),
    scheduledDraftLogs: (limit = 50) =>
      request<{ logs: ScheduledPublishLog[] }>(`/automations/scheduled-drafts/logs?limit=${limit}`).then((r) => r.logs),
    scheduledDraftCadence: (timezone?: string, options?: ReadOptions) => {
      const qs = timezone ? `?timezone=${seg(timezone)}` : "";
      return read<DraftScheduleCadence>(`/automations/scheduled-drafts/cadence${qs}`, options);
    },
    saveScheduledDraftCadence: (body: DraftScheduleCadenceBody) =>
      putJson<DraftScheduleCadence>("/automations/scheduled-drafts/cadence", body),
    bulkScheduleDrafts: (
      conversationIds: string[],
      marketplaces: string[],
      options: { mode: "cadence"; timezone?: string } | { mode?: "specific"; publishAt: string },
    ) =>
      postJson<BulkScheduleResult>("/automations/scheduled-drafts/bulk-schedule", options.mode === "cadence"
            ? {
                conversation_ids: conversationIds,
                mode: "cadence",
                marketplaces,
                confirm: true,
                timezone: options.timezone,
              }
            : {
                conversation_ids: conversationIds,
                mode: "specific",
                publish_at: options.publishAt,
                marketplaces,
                confirm: true,
              },),
    bulkUnscheduleDrafts: (conversationIds: string[]) =>
      postJson<BulkScheduleResult>("/automations/scheduled-drafts/bulk-unschedule", { conversation_ids: conversationIds }),
    autoRelistRules: () => request<{ rules: AutoRelistRule[] }>("/automations/auto-relist").then((r) => r.rules),
    autoRelistCadence: (timezone?: string, options?: ReadOptions) => {
      const qs = timezone ? `?timezone=${seg(timezone)}` : "";
      return read<RelistScheduleCadence>(`/automations/auto-relist/cadence${qs}`, options);
    },
    saveAutoRelistCadence: (body: RelistScheduleCadenceBody) =>
      putJson<RelistScheduleCadence>("/automations/auto-relist/cadence", body),
    autoRelistScheduled: (marketplace?: AutoRelistMarketplace, limit = 100, options?: ReadOptions) => {
      const params = new URLSearchParams({ limit: String(limit) });
      if (marketplace) params.set("marketplace", marketplace);
      return read<{ scheduled: ScheduledRelistItem[] }>(`/automations/auto-relist/scheduled?${params}`, options).then((r) => r.scheduled);
    },
    autoRelistRefreshes: (options?: ReadOptions) =>
      read<{ items: RelistRefresh[] }>("/automations/auto-relist/refreshes", options).then((r) => r.items),
    keepRelistingAtFloor: (id: string) =>
      postJson<{ ok: true }>(`/automations/auto-relist/refreshes/${seg(id)}/keep-at-floor`, { confirm: true }),
    extraRelistCycle: (id: string) =>
      postJson<{ ok: true }>(`/automations/auto-relist/refreshes/${seg(id)}/extra-cycle`, { confirm: true }),
    skipAutoRelistScheduled: (scheduleId: string) =>
      del<{ ok: boolean; id: string; marketplace: AutoRelistMarketplace; reflowed_count: number }>(`/automations/auto-relist/scheduled/${seg(scheduleId)}`),
    autoRelistLogs: (marketplace?: AutoRelistMarketplace, limit = 50) => {
      const params = new URLSearchParams({ limit: String(limit) });
      if (marketplace) params.set("marketplace", marketplace);
      return request<{ logs: AutoRelistLog[] }>(`/automations/auto-relist/logs?${params}`).then((r) => r.logs);
    },
    saveAutoRelistRule: (marketplace: AutoRelistMarketplace, body: AutoRelistRuleBody) =>
      putJson<AutoRelistRule>(`/automations/auto-relist/${seg(marketplace)}`, body),
    runAutoRelist: async () => {
      try {
        return await postJson<{ ok: boolean; outcomes: AutoRelistLog[] }>("/automations/auto-relist/run");
      } catch (error) {
        if (error instanceof ApiRequestError && error.status === 0) {
          throw new Error(
            "Could not reach the server while running due relists. Check the auto-relist log — the pass may still have finished.",
          );
        }
        if (error instanceof TypeError) {
          throw new Error(
            "Could not reach the server while running due relists. Check the auto-relist log — the pass may still have finished.",
          );
        }
        throw error;
      }
    },
  },
  draftSchedule: {
    get: (convId: string) => request<DraftScheduleState>(`/conversations/${seg(convId)}/schedule`),
    setReady: (convId: string, readyToList: boolean) =>
      putJson<DraftScheduleState>(`/conversations/${seg(convId)}/schedule/ready`, { ready_to_list: readyToList } satisfies ReadyToListInput),
    /** Put the draft on hold with a short reason, or clear the hold with null. Holding unschedules it. */
    setHold: (convId: string, reason: string | null) =>
      putJson<DraftScheduleState>(`/conversations/${seg(convId)}/schedule/hold`, { reason } satisfies DraftHoldInput),
    schedule: (
      convId: string,
      options:
        | { mode: "cadence"; marketplaces: string[]; confirmedEbayAdRate?: string; timezone?: string }
        | { mode?: "specific"; publishAt: string; marketplaces: string[]; confirmedEbayAdRate?: string },
    ) =>
      postJson<DraftScheduleState>(`/conversations/${seg(convId)}/schedule`, options.mode === "cadence"
            ? ({
                mode: "cadence",
                marketplaces: options.marketplaces,
                confirm: true,
                confirmed_ebay_ad_rate: options.confirmedEbayAdRate,
                timezone: options.timezone,
              } satisfies DraftScheduleInput)
            : ({
                mode: "specific",
                publish_at: options.publishAt,
                marketplaces: options.marketplaces,
                confirm: true,
                confirmed_ebay_ad_rate: options.confirmedEbayAdRate,
              } satisfies DraftScheduleInput),),
    unschedule: (convId: string) =>
      del<DraftScheduleState>(`/conversations/${seg(convId)}/schedule`),
  },
  errors: {
    list: () => request<RelistGap[]>("/errors"),
  },

  stockLocations: {
    list: () => request<StockLocations>("/stock-locations"),
    create: (body: { name: string; postal_code: string }) =>
      postJson<StockLocations>("/stock-locations", body),
    update: (id: string, body: { name: string; postal_code: string }) =>
      patchJson<StockLocations>(`/stock-locations/${seg(id)}`, body),
    remove: (id: string) => del<StockLocations>(`/stock-locations/${seg(id)}`),
  },

  ebay: {
    importCandidates: (page: number) => request<MarketplaceImportPage>(`/ebay/import/active?page=${page}`),
    importListing: (listingId: string, linkConversationId?: string) => postJson<MarketplaceImportResult>("/ebay/import", { listing_id: listingId, ...(linkConversationId ? { link_conversation_id: linkConversationId } : {}) }),
    /** Import all: a listing that looks like an existing item is left for the seller, not imported. */
    importNew: (listingId: string) => postJson<MarketplaceImportResult | MarketplaceImportHeld>("/ebay/import", { listing_id: listingId, unless_matched: true }),
    read: (section: string, params: Record<string, string | number> = {}) =>
      request<EbayPageData>(`/ebay/read/${seg(section)}?${new URLSearchParams(Object.entries(params).map(([key, value]) => [key, String(value)]))}`),
    listing: (id: string) => request<EbayListing>(`/ebay/listing/${seg(id)}`),
    preview: (kind: string, payload: EbayPayload) => postJson<EbayReview>("/ebay/actions/preview", { kind, payload }),
    confirm: (id: string, kind: string, payload: EbayPayload) => postJson<EbayResult>("/ebay/actions/confirm", { id, kind, payload, confirm: true }),
    checked: (id: string) => postJson<OkResponse>(`/ebay/actions/${seg(id)}/checked`, { confirm: true }),
    grant: (features: string[]) => postJson<{ authorizeUrl: string }>("/marketplace-accounts/ebay/connect", { features }),
    imageSearch: (data: string, mime: string, offset = 0) => postJson<EbayPageData>(`/ebay/research/image?offset=${offset}`, { data, mime }),
    listingProfiles: () => request<{
      fulfillment: { id: string; title: string }[];
      payment: { id: string; title: string }[];
      return: { id: string; title: string }[];
      locations: { id: string; title: string }[];
    }>("/ebay/listing-profiles"),
    listingDefaults: () => request<{
      fulfillment_policy_id?: string; payment_policy_id?: string; return_policy_id?: string; merchant_location_key?: string;
    }>("/ebay/listing-defaults"),
    setListingDefaults: (defaults: {
      fulfillment_policy_id?: string; payment_policy_id?: string; return_policy_id?: string; merchant_location_key?: string;
    }) => putJson<{
      fulfillment_policy_id?: string; payment_policy_id?: string; return_policy_id?: string; merchant_location_key?: string;
    }>("/ebay/listing-defaults", defaults),
  },
  ebayOffers: {
    status: () => request<EbayOffersStatus>("/ebay-offers"),
    preview: (selections: EbayOfferSelection[], discountPercent: number, waterfallSteps?: EbayWaterfallStep[]) =>
      postJson<{ offers: EbayOffer[] }>("/ebay-offers/preview", {
          selections,
          discount_percent: discountPercent,
          ...(waterfallSteps?.length ? { waterfall_steps: waterfallSteps } : {}),
        }),
    send: (attemptIds: string[]) => postJson<{ offers: EbayOffer[] }>("/ebay-offers/send", { attempt_ids: attemptIds, confirm: true }),
    enable: (attemptIds: string[]) => postJson<OkResponse>("/ebay-offers/enable", { attempt_ids: attemptIds, confirm: true }),
    enableAll: (discountPercent: number, minimumPrice: string, waterfallSteps?: EbayWaterfallStep[]) =>
      postJson<OkResponse>("/ebay-offers/enable-all", {
          discount_percent: discountPercent,
          minimum_price: minimumPrice || null,
          confirm: true,
          ...(waterfallSteps?.length ? { waterfall_steps: waterfallSteps } : {}),
        }),
    pause: (ruleId?: string) => postJson<OkResponse>(ruleId ? `/ebay-offers/rules/${seg(ruleId)}/pause` : "/ebay-offers/pause"),
    checked: (attemptId: string) => postJson<OkResponse>(`/ebay-offers/attempts/${seg(attemptId)}/checked`, { confirm: true }),
  },
  directConnections: {
    status: () => request<DirectConnectionsStatus>("/marketplace-accounts"),
    connect: (marketplace: DirectMarketplace) =>
      postJson<{ authorizeUrl: string }>(`/marketplace-accounts/${seg(marketplace)}/connect`),
    finish: (marketplace: DirectMarketplace, state: string, claim: string) =>
      postJson<{ marketplace: DirectMarketplace; label: string | null }>(`/marketplace-accounts/${seg(marketplace)}/finish`, { state, claim }),
    cancel: (marketplace: DirectMarketplace) =>
      del<OkResponse>(`/marketplace-accounts/${seg(marketplace)}/connect`),
    disconnect: (marketplace: DirectMarketplace) =>
      del<OkResponse>(`/marketplace-accounts/${seg(marketplace)}`),
  },
  marketplaceSessions: {
    status: () => request<ExtensionSessions>("/marketplaces/sessions"),
    connect: (marketplace: ExtensionSessionMarket) =>
      postJson<ExtensionSessionConnect>(`/marketplaces/${seg(marketplace)}/connect`),
  },
  cloudSessions: {
    status: (options?: ReadOptions) => read<MarketplaceCloudSessions>("/cloud-sessions", options),
    connectToken: (marketplace: ExtensionSessionMarket) =>
      postJson<CloudConnectTokenResponse>(`/cloud-sessions/${seg(marketplace)}/connect-token`),
    verify: (marketplace: ExtensionSessionMarket) =>
      postJson<MarketplaceCloudResult>(`/cloud-sessions/${seg(marketplace)}/verify`),
    disconnect: (marketplace: ExtensionSessionMarket) =>
      del<MarketplaceCloudResult>(`/cloud-sessions/${seg(marketplace)}`),
  },
  marketplaceListings: {
    checkRemoval: (convId: string, marketplace: DelistMarketplace) =>
      postJson<MarketplaceListings>(`/conversations/${seg(convId)}/marketplace-listings/${seg(marketplace)}/check-removal`),
    get: (convId: string, options?: ReadOptions) => read<MarketplaceListings>(`/conversations/${seg(convId)}/marketplace-listings`, options),
    delist: (convId: string, marketplaces: DelistMarketplace[]) =>
      postJson<MarketplaceListings>(`/conversations/${seg(convId)}/marketplace-listings/delist`, { marketplaces, confirm: true }),
    /** `relinkDeleted`: the seller checked that the listing Anteroom deleted is still live. */
    mark: (convId: string, marketplace: DelistMarketplace, state: MarketplaceMark, url?: string, relinkDeleted = false, expectedJobId?: string) =>
      postJson<MarketplaceListings>(`/conversations/${seg(convId)}/marketplace-listings/${seg(marketplace)}/mark`, { state, ...(url ? { url } : {}), ...(relinkDeleted ? { relink_deleted: true } : {}),
          ...(expectedJobId ? { expected_job_id: expectedJobId } : {}) }),
    recordSale: (convId: string, sale: SellerSale) =>
      postJson<SellerSaleResult>(`/conversations/${seg(convId)}/marketplace-listings/sold`, sale),
    checkSales: (convId: string) =>
      postJson<SalesCheck>(`/conversations/${seg(convId)}/marketplace-listings/check-sales`),
    history: (convId: string, marketplace?: DelistMarketplace, options?: ReadOptions) =>
      read<MarketplaceHistoryResponse>(
        `/listings/${seg(convId)}/marketplace-history${marketplace ? `?marketplace=${seg(marketplace)}` : ""}`,
        options,
      ),
  },
  nativeMarketplaces: {
    refreshForm: (convId: string, marketplace: string, revisionId: string, options?: ReadOptions) =>
      refreshMarketplaceForm(convId, marketplace, revisionId, options),
    form: (convId: string, marketplace: string, revisionId?: string | null, options?: ReadOptions) =>
      read<MarketplaceForm>(
        `/conversations/${seg(convId)}/native-marketplaces/${seg(marketplace)}/form${revisionId ? `?revision_id=${seg(revisionId)}` : ""}`,
        options,
      ),
    status: (convId: string, options?: ReadOptions) => read<NativeDrafts>(`/conversations/${seg(convId)}/native-marketplaces`, options),
    /** One answer for every marketplace. Screens asking about the same revision at once share one server build. */
    preflight: (convId: string, revisionId?: string | null) =>
      request<NativePreflight>(`/conversations/${seg(convId)}/native-marketplaces/preflight${
        revisionId ? `?revision_id=${seg(revisionId)}` : ""}`),
    /** The fields each listing still needs per marketplace; the inventory asks for the rows on screen. */
    readiness: (convIds: readonly string[]) =>
      request<{ listings: Record<string, ListingReadiness> }>(
        `/listing-readiness?${convIds.map((id) => `ids=${seg(id)}`).join("&")}`),
    /** Cached display cells and readiness for one marketplace tab across the inventory rows on screen. */
    sheet: (marketplace: NativeMarketplace, convIds: readonly string[]) =>
      request<ListingSheetResponse>(
        `/listing-sheet?marketplace=${seg(marketplace)}&${convIds.map((id) => `ids=${seg(id)}`).join("&")}`),
    list: (convId: string, marketplace: NativeMarketplace, revisionId: string, confirmedEbayAdRate?: string) =>
      postJson<NativeDraft>(`/conversations/${seg(convId)}/native-marketplaces/${seg(marketplace)}/list`, { revision_id: revisionId, confirm: true, confirmed_ebay_ad_rate: confirmedEbayAdRate } satisfies ListRequest),
    update: (convId: string, marketplace: NativeMarketplace, revisionId: string, confirmedEbayAdRate?: string) =>
      postJson<NativeDraft>(`/conversations/${seg(convId)}/native-marketplaces/${seg(marketplace)}/update`, { revision_id: revisionId, confirm: true, confirmed_ebay_ad_rate: confirmedEbayAdRate } satisfies ListRequest),
    cancel: (convId: string, marketplace: NativeMarketplace) =>
      postJson<NativeDraft>(`/conversations/${seg(convId)}/native-marketplaces/${seg(marketplace)}/cancel`),
    reset: (convId: string, marketplace: NativeMarketplace) =>
      postJson<NativeDraft>(`/conversations/${seg(convId)}/native-marketplaces/${seg(marketplace)}/reset`, { confirm: true }),
    check: (convId: string, marketplace: NativeMarketplace, draftUrl?: string) =>
      postJson<NativeDraft>(`/conversations/${seg(convId)}/native-marketplaces/${seg(marketplace)}/check`, draftUrl ? { draft_url: draftUrl } : {}),
  },
  templates: {
    list: () => request<{templates: ListingTemplate[]}>("/listing-templates"),
    source: (id: string) => request<TemplateSource>(`/listing-templates/source/${seg(id)}`),
    save: (body: TemplateSave, id?: string) => request<ListingTemplate>(id ? `/listing-templates/${seg(id)}` : "/listing-templates", { method: id ? "PUT" : "POST", body: JSON.stringify(body) }),
    remove: (id: string, revision: number) => del<OkResponse>(`/listing-templates/${seg(id)}?expected_revision=${revision}`),
    draft: (id: string, body: TemplateDraft) => postJson<{conversation_id:string}>(`/listing-templates/${seg(id)}/draft`, body),
    draftResult: (id: string, requestId: string) => request<{conversation_id:string}>(`/listing-templates/${seg(id)}/draft-result/${seg(requestId)}`),
    preview: (id: string, body: TemplateApply) => postJson<TemplateReview>(`/listing-templates/${seg(id)}/apply-preview`, body),
    apply: (id: string, body: TemplateApproval) => postJson<{ok:boolean;changed:boolean}>(`/listing-templates/${seg(id)}/apply`, body),
  },
  bulkEdit: {
    preview: (conversationIds: string[], edits: BulkEdits) => postJson<{ rows: BulkReviewRow[] }>("/listings/bulk-edit/preview", { conversation_ids: conversationIds, edits }),
    apply: (edits: BulkEdits, rows: BulkReviewToken[]) => postJson<BulkEditResult>("/listings/bulk-edit/apply", { edits, rows }),
    /** Keep, shorten or write one item's marketplace text, saved as a local edit. Never sends anything. */
    marketplaceText: (conversationId: string, body: { marketplaces: RuleMarketplace[]; mode: TextMode; expected_revision_id?: string | null }) =>
      postJson<MarketplaceTextResult>(`/listings/bulk-edit/marketplace-text/${seg(conversationId)}`, body),
  },
  bulkMarketplace: {
    preview: (conversationIds: string[], action: BulkMarketplaceAction, marketplaces: DelistMarketplace[]) =>
      postJson<BulkMarketplacePreview>("/listings/marketplace-actions/preview", { conversation_ids: conversationIds, action, marketplaces }),
    perform: (body: BulkMarketplacePerform) =>
      postJson<BulkMarketplaceResult>("/listings/marketplace-actions/perform", body),
  },
  promotions: {
    history: () => request<PromotionHistory>("/promotions"),
    floors: (conversationIds: string[], marketplace: PromotionMarketplace) =>
      postJson<Record<string, PromotionFloor>>("/promotions/floors", { conversation_ids: conversationIds, marketplace }),
    preview: (body: PromotionPreviewRequest) =>
      postJson<PromotionPreview>("/promotions/preview", body),
    perform: (id: string, shippingDiscountId?: string) =>
      postJson<PromotionResult>(`/promotions/${seg(id)}/perform`, { confirm: true, ...(shippingDiscountId ? { shipping_discount_id: shippingDiscountId } : {}) }),
    check: (id: string) => postJson<Promotion>(`/promotions/${seg(id)}/check`),
    markChecked: (id: string) =>
      postJson<Promotion>(`/promotions/${seg(id)}/checked`, { confirm: true }),
    saveFloors: (marketplace: PromotionMarketplace, floors: Record<string, string>) =>
      putJson<Record<string, PromotionFloor>>("/promotions/floors", { marketplace, floors }),
  },
  promotionAutomations: {
    list: () => request<PromotionAutomations>("/promotion-automations"),
    create: (body: PromotionAutomationBody) =>
      postJson<PromotionAutomation>("/promotion-automations", body),
    update: (id: string, body: PromotionAutomationBody) =>
      putJson<PromotionAutomation>(`/promotion-automations/${seg(id)}`, body),
    remove: (id: string) => del<{ ok: boolean }>(`/promotion-automations/${seg(id)}`),
    enable: (id: string) =>
      postJson<PromotionAutomation>(`/promotion-automations/${seg(id)}/enable`, { confirm: true }),
    pause: (id: string) => postJson<{ ok: boolean }>(`/promotion-automations/${seg(id)}/pause`),
    pauseAll: () => postJson<{ paused: number }>("/promotion-automations/pause"),
    coverage: (id: string) => request<PromotionCoverage>(`/promotion-automations/${seg(id)}/coverage`),
    activity: (id: string) => request<PromotionActivity>(`/promotion-automations/${seg(id)}/activity`),
  },
  /** Hosted only: deletes the signed-in seller's account. Live marketplace listings are left alone. */
  account: {
    delete: () => del<{ deleted: boolean }>("/account", { confirm: true }),
  },
  bulkDelete: {
    preview: (conversationIds: string[]) =>
      postJson<{ rows: BulkDeleteRow[] }>("/listings/bulk-delete/preview", { conversation_ids: conversationIds }),
    delete: (rows: { conversation_id: string; review_token: string }[]) =>
      postJson<BulkDeleteResult>("/listings/bulk-delete/delete", { rows, confirm: true }),
  },
  salesLedger: {
    list: (filters: SalesLedgerFilters, page = 1) => request<SalesLedgerPage>(`/sales-ledger?${salesLedgerParams(filters, page)}`),
    get: (saleId: string) => request<SalesLedgerRow>(`/sales-ledger/${seg(saleId)}`),
    save: (saleId: string, body: FinancialSave, timezone = browserTimeZone()) =>
      putJson<SalesLedgerRow>(`/sales-ledger/${seg(saleId)}/financials?${new URLSearchParams({ timezone })}`, body),
    remove: (saleId: string, expectedRevision: number) => del<{ deleted: string }>(`/sales-ledger/${seg(saleId)}?${new URLSearchParams({ expected_revision: String(expectedRevision) })}`),
    returnSale: (saleId: string, body: ReturnInput) => postJson<{ return: SaleReturn; sale: SalesLedgerRow }>(`/sales-ledger/${seg(saleId)}/return`, body),
    salesCsv: (filters: SalesLedgerFilters) => `${BASE}/sales-ledger/export/sales.csv?${salesLedgerParams(filters)}`,
    inventoryCsv: () => `${BASE}/sales-ledger/export/inventory.csv`,
  },
  marketplaceSales: {
    recover: (body: OrderRecoveryRequest) => postJson<OrderRecoveryResult>("/marketplace-sales/recover", body),
    reconcile: (marketplace?: string) => postJson<{ matched: number; unmatched: number }>(`/marketplace-sales/reconcile${marketplace ? `?${new URLSearchParams({ marketplace })}` : ""}`),
    list: (options: { state?: MarketplaceSaleState; conversationId?: string } = {}, readOptions?: ReadOptions) => {
      const params = new URLSearchParams({ state: options.state ?? "new" });
      if (options.conversationId) params.set("conversation_id", options.conversationId);
      return read<{ sales: MarketplaceSale[] }>(`/marketplace-sales?${params}`, readOptions);
    },
    dismiss: (saleId: string) => postJson<OkResponse>(`/marketplace-sales/${seg(saleId)}/dismiss`),
    stillListed: (readOptions?: ReadOptions) => read<StillListedResponse>("/marketplace-sales/still-listed", readOptions),
    tracker: (limit = 200) => request<SaleTrackerResponse>(`/marketplace-sales/tracker?limit=${limit}`),
    retryTrackerEvent: (eventId: string) =>
      postJson<{ ok: boolean; outcome: SaleSyncOutcome }>(`/marketplace-sales/tracker/${seg(eventId)}/retry`),
  },
  health: () => request<{ status: string; version: string }>("/health"),

  status: (options?: ReadOptions) =>
    read<{
      version: string;
      provider_configured: boolean;
      extension_connected: boolean;
      active_job_id: string | null;
      packaged?: boolean;
      chrome_available?: boolean;
      conversations?: number;
      setup_guide_dismissed?: boolean;
      sandbox?: boolean;
      data_dir?: string;
    }>("/status", options),

  generationFeedback: {
    get: (id: string) => read<{ revision_id: string; feedback: GenerationRating | null } | null>(`/conversations/${seg(id)}/generation-feedback`),
    save: (id: string, revisionId: string, feedback: GenerationRating) => putJson<GenerationRating>(`/conversations/${seg(id)}/generation-feedback`, { revision_id: revisionId, ...feedback }),
    summary: () => read<{ up: number; down: number; issues: Record<string, number> }>("/generation-feedback"),
  },
  bundles: {
    preview: (componentIds: string[]) =>
      postJson<BundlePreviewResponse>("/bundles/preview", { component_ids: componentIds }),
    create: (body: BundleCreateInput) =>
      postJson<BundleCreateResponse>("/bundles", body),
    get: (bundleId: string) =>
      read<BundleView>(`/bundles/${seg(bundleId)}`),
    updateComponents: (bundleId: string, body: BundleComponentsUpdateInput) =>
      patchJson<BundleView>(`/bundles/${seg(bundleId)}/components`, body),
    unbundle: (bundleId: string, confirm: boolean) =>
      postJson<{ released: string[] }>(`/bundles/${seg(bundleId)}/unbundle`, { confirm }),
  },
  conversations: {
    copyBatchPreview: (ids: string[]) => postJson<{ rows: BatchCopyPreviewRow[] }>("/listings/copies/preview", { conversation_ids: ids }),
    copyResult: (id: string, requestId: string) => request<Conversation>(`/conversations/${seg(id)}/copy-result/${seg(requestId)}`),
    copyPreview: (id: string) => request<CopyPreview>(`/conversations/${seg(id)}/copy-preview`),
    copy: (id: string, body: CopyListingRequest) => postJson<Conversation>(`/conversations/${seg(id)}/copy`, body),
    list: (options?: ReadOptions) => read<ConversationSummary[]>("/conversations", options),
    get: (id: string, options?: ReadOptions) => read<Conversation>(`/conversations/${seg(id)}`, options),
    /** Item Details as Regenerate will start from them; nothing is saved. */
    regenerateDetails: (id: string) => read<{ notes: string | null }>(`/conversations/${seg(id)}/regenerate-details`),
    create: (body?: ConversationInput) =>
      postJson<Conversation>("/conversations", body || {}),
    update: (id: string, body: ConversationInput) =>
      patchJson<Conversation>(`/conversations/${seg(id)}`, body),
    /** Stars or unstars an item. Not an edit: the item keeps its place and its last-updated time. */
    setFavorite: (id: string, favorite: boolean) =>
      putJson<FavoriteResult>(`/conversations/${seg(id)}/favorite`, { favorite } satisfies FavoriteInput),
    setEditFlags: (input: EditFlagsInput) => putJson<EditFlagResult[]>("/conversations/edit-flags", input),
    /** Deletes a new listing only while it is still blank; the server decides. `keepalive` outlives a closing tab. */
    discardBlank: (id: string, options?: { keepalive?: boolean }) =>
      request<{ discarded: boolean }>(`/conversations/${seg(id)}/discard-blank`, { method: "POST", keepalive: options?.keepalive }),
    settle: (id: string) =>
      postJson<Conversation>(`/conversations/${seg(id)}/settle`),
    unsettle: (id: string) =>
      postJson<Conversation>(`/conversations/${seg(id)}/unsettle`),
    stop: (id: string) =>
      postJson<{ ok: boolean }>(`/conversations/${seg(id)}/stop`),
    cancelGeneration: (id: string) =>
      postJson<{ ok: boolean }>(`/conversations/${seg(id)}/generate/cancel`),
    activity: (id: string, options?: ReadOptions) => read<ConversationActivity>(`/conversations/${seg(id)}/activity`, options),
    messages: (id: string, options?: ReadOptions) => read<Message[]>(`/conversations/${seg(id)}/messages`, options),
    /** The item's photos, or with `marketplace` the photos added on that marketplace's form only. */
    photos: (id: string, marketplace?: string, options?: ReadOptions) =>
      read<ListingPhoto[]>(`/conversations/${seg(id)}/photos${marketplace ? `?marketplace=${seg(marketplace)}` : ""}`, options),
    deletePhoto: (convId: string, photoId: string) =>
      del<OkResponse>(`/conversations/${seg(convId)}/photos/${seg(photoId)}`),
    /** Rotate the stored image clockwise by `degrees` (90, -90 or 180). */
    rotatePhoto: (convId: string, photoId: string, degrees: 90 | -90 | 180) =>
      postJson<ListingPhoto>(`/conversations/${seg(convId)}/photos/${seg(photoId)}/rotate`, { degrees }),
    /** Replace a photo's edits; the server renders them from the kept original. */
    editPhoto: (convId: string, photoId: string, edits: PhotoEdits) =>
      putJson<ListingPhoto>(`/conversations/${seg(convId)}/photos/${seg(photoId)}/edits`, edits),
    resetPhoto: (convId: string, photoId: string) =>
      del<ListingPhoto>(`/conversations/${seg(convId)}/photos/${seg(photoId)}/edits`),
    /** AI Studio (Photoroom) on several photos at once; each keeps its upload so Reset returns to it. */
    photoStudio: (convId: string, photoIds: string[], options: StudioOptions, signal?: AbortSignal, review?: PhotoStudioRequest["review"]) =>
      postJson<PhotoStudioResult>(`/conversations/${seg(convId)}/photos/studio`, { photo_ids: photoIds, options, review } satisfies PhotoStudioRequest, { signal: signal }),
    /** A smaller JPEG of unsaved edits; `crop: false` keeps the whole frame to draw the crop on. */
    previewPhotoEdits: async (convId: string, photoId: string, edits: PhotoEdits, crop: boolean, signal?: AbortSignal) => {
      const res = await studioFetch(`${BASE}/conversations/${seg(convId)}/photos/${seg(photoId)}/edits/preview?crop=${crop}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(edits),
        signal,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(errorMessage(body, "Preview failed"));
      }
      return res.blob();
    },
    delete: (id: string) =>
      del<DeleteConversationResult>(`/conversations/${seg(id)}`),
    reset: (id: string, opts?: { keepInputs?: boolean }) =>
      requestWithTimeout<Conversation>(`/conversations/${seg(id)}/reset`, {
        method: "POST",
        body: JSON.stringify({ keep_inputs: Boolean(opts?.keepInputs) }),
      }, "Resetting the listing took too long. Check the listing before trying Regenerate again; you do not need to restart Anteroom."),
    reorderPhotos: (convId: string, orderedIds: string[]) =>
      patchJson<OkResponse>(`/conversations/${seg(convId)}/photos/order`, orderedIds),
    // The composer needs the write acknowledgement, independent of the photo list read.
    uploadListingPhoto: async (convId: string, file: File): Promise<void> => {
      if (hasHostedApiSession()) {
        await trackPhotoUpload(convId, async () => {
          if (file.size > 10 * 1024 * 1024) throw new Error(`${file.name}: choose a photo smaller than 10 MB.`);
          const response = await postHostedPhoto(convId, file);
          if (!response.ok) throw new Error(`${file.name}: could not upload this photo.`);
        });
        return;
      }
      const result = await api.conversations.uploadPhotos(convId, [file]);
      if (result.count !== 1) {
        throw new Error(result.errors?.join("; ") || `${file.name}: could not upload this photo.`);
      }
    },
    uploadPhotos: (convId: string, files: File[], marketplace?: string): Promise<PhotoUploadResult> => trackPhotoUpload(convId, async () => {
      if (hasHostedApiSession()) return (async () => {
        const uploaded = new Map<string, string>(); const errors: string[] = [];
        // General uploads can be saved speculatively and reordered afterwards; a
        // marketplace form's photos have no reorder route, so keep those in order.
        const uploadLimit = marketplace ? 1 : 4;
        const outcomes = await mapWithConcurrency(files, uploadLimit, async (file) => {
          if (file.size > 10 * 1024 * 1024) return { error: `${file.name}: choose a photo smaller than 10 MB.` };
          try {
            const response = await postHostedPhoto(convId, file, marketplace);
            if (!response.ok) return { error: `${file.name}: could not upload this photo.` };
            return { id: (await response.json()).id, name: file.name };
          } catch {
            return { error: `${file.name}: could not upload this photo. Check your connection and try again.` };
          }
        });
        for (const outcome of outcomes) {
          if (outcome.error) errors.push(outcome.error);
          else if (outcome.id) uploaded.set(outcome.id, outcome.name!);
        }
        if (uploaded.size === 0) {
          return { ok: errors.length === 0, count: 0, photos: [], errors };
        }
        let photos: ListingPhoto[] = [];
        try {
          photos = await request<ListingPhoto[]>(`/conversations/${seg(convId)}/photos${marketplace ? `?marketplace=${seg(marketplace)}` : ""}`);
        } catch {
          errors.push("Some photos were saved, but Anteroom couldn't refresh the photo list. Check your connection and reload.");
        }
        if (!marketplace) {
          const general = photos.filter(photo => !photo.marketplace);
          const existing = general.filter(photo => !uploaded.has(photo.id)).map(photo => photo.id);
          const selected = outcomes.flatMap(outcome => outcome.id ? [outcome.id] : []);
          const orderedIds = [...existing, ...selected];
          const sameSet = orderedIds.length === general.length && new Set(orderedIds).size === general.length;
          if (sameSet && orderedIds.some((id, index) => id !== general[index]?.id)) {
            try {
              await api.conversations.reorderPhotos(convId, orderedIds);
              photos = [...general.filter(photo => !uploaded.has(photo.id)),
                ...selected.flatMap(id => general.filter(photo => photo.id === id))];
            } catch {
              errors.push("Some photos were saved, but Anteroom couldn't save their order. Drag them into order or try again.");
            }
          }
        }
        // Hosted storage uses a generic name. Keep this upload's source names
        // by ID, so preview rotations cannot shift after a failed upload.
        return { ok: errors.length === 0, count: uploaded.size,
          photos: photos.filter(photo => uploaded.has(photo.id)).map(photo => ({ ...photo, original_filename: uploaded.get(photo.id)! })), errors };
      })();
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      if (marketplace) form.append("marketplace", marketplace);
      return studioFetch(`${BASE}/conversations/${seg(convId)}/photos`, { method: "POST", body: form }).then(
        async (r) => {
          const data = await r.json();
          if (!r.ok) {
            throw new Error(data.detail || `Upload failed: ${r.status}`);
          }
          return data;
        }
      );
    }),
  },

  similarItems: {
    list: () => request<SimilarItems>("/similar-items"),
    dismiss: (firstId: string, secondId: string) =>
      postJson<{ ok: boolean }>("/similar-items/dismiss", { first_id: firstId, second_id: secondId }),
    merge: (keepId: string, mergeId: string) =>
      postJson<SimilarMerge>("/similar-items/merge", { keep_id: keepId, merge_id: mergeId }),
  },

  listings: {
    get: (convId: string, options?: ReadOptions) => read<ListingDocument>(`/conversations/${seg(convId)}/listing`, options),
    /** The marketplace forms for this listing's category (the eBay and Etsy editors read these). */
    fields: (convId: string, options?: ReadOptions) =>
      read<{ ok: boolean; forms: MarketplaceForm[] }>(`/conversations/${seg(convId)}/vendoo-api/fields`, options),
    update: (convId: string, listing: ListingData, expectedRevisionId: string) =>
      putJson<ListingSaveResult>(`/conversations/${seg(convId)}/listing`, { listing, expected_revision_id: expectedRevisionId } satisfies ListingSave),
    validate: (convId: string) =>
      postJson<ListingValidation>(`/conversations/${seg(convId)}/listing/validate`),
    revisions: (convId: string) => request<ListingRevision[]>(`/conversations/${seg(convId)}/revisions`),
    revision: (convId: string, revisionId: string) =>
      request<{ id: string; listing: ListingData }>(`/conversations/${seg(convId)}/revisions/${seg(revisionId)}`),
    restore: (convId: string, revisionId: string, expectedRevisionId: string) =>
      postJson<RevisionRestoreResult>(`/conversations/${seg(convId)}/revisions/${seg(revisionId)}/restore`, { expected_revision_id: expectedRevisionId }),
    priceDropPreview: (convId: string) =>
      postJson<PriceDropPreview>(`/conversations/${seg(convId)}/price-drop/preview`),
    /** Stream sold comps: each source's progress, then the preview they imply. */
    priceDropComps: async (
      convId: string,
      handlers: {
        onSource: (source: PriceDropCompsSource) => void;
        onStep: (text: string) => void;
        onPreview: (preview: PriceDropPreview) => void;
      },
      signal?: AbortSignal,
    ): Promise<void> => {
      const res = await studioFetch(`${BASE}/conversations/${seg(convId)}/price-drop/comps`, {
        method: "POST",
        headers: { Accept: "text/event-stream" },
        cache: "no-store",
        signal,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(errorMessage(body, `Request failed: ${res.status}`));
      }
      let failure = "";
      await readSse(res, (event, data) => {
        if (event === "source") handlers.onSource(JSON.parse(data) as PriceDropCompsSource);
        else if (event === "step") handlers.onStep(data);
        else if (event === "preview") handlers.onPreview(JSON.parse(data) as PriceDropPreview);
        else if (event === "error") failure = data;
      });
      if (failure) throw new Error(failure);
    },
    applyPriceDrop: (
      convId: string,
      body: {
        price: number;
        expected_revision_id: string;
        percent?: number | null;
        mode: "percent" | "comps" | "custom";
        allow_increase?: boolean;
      },
    ) =>
      requestWithTimeout<PriceDropApplyResult>(`/conversations/${seg(convId)}/price-drop`, {
        method: "POST",
        body: JSON.stringify(body),
      }, "Saving the price took too long. Check the listing's price before confirming again; you do not need to restart Anteroom."),
    /** A suggested markdown for each listing, from the seller's own sales. Changes nothing. */
    markdownPreview: (conversationIds: string[]) =>
      postJson<{ rows: MarkdownPreviewRow[] }>("/price-drop/batch/preview", { conversation_ids: conversationIds }),
    /** Save confirmed prices as Studio revisions. */
    applyMarkdowns: (drops: MarkdownDropRequest[]) =>
      requestWithTimeout<MarkdownApplyResult>("/price-drop/batch", {
        method: "POST",
        body: JSON.stringify({ drops }),
      }, "Saving the prices took too long. Check the listings' prices before applying again; you do not need to restart Anteroom."),
  },

  jobs: {
    queue: (options?: ReadOptions) => read<{
      work: { conversation_id: string; title: string; detail: string }[];
      jobs: Job[];
    }>("/jobs/queue", options),
    list: (conversationId?: string, options?: ReadOptions) => {
      const query = conversationId ? `?conversation_id=${seg(conversationId)}` : "";
      return read<Job[]>(`/jobs${query}`, options);
    },
    cancel: (id: string) => postJson<Job>(`/jobs/${seg(id)}/cancel`),
  },

  settings: {
    pricingRules: () => request<PricingRules>("/settings/pricing-rules"),
    setPricingRules: (body: PricingRulesUpdate) =>
      putJson<PricingRules>("/settings/pricing-rules", body),
    /** The listing with its marketplace prices back on the rules; the caller saves it. */
    applyPricingRules: (listing: ListingData, marketplaces?: RuleMarketplace[]) =>
      postJson<TransformedListing>("/settings/pricing-rules/apply", { listing, marketplaces }),
    shippingPresets: () => request<ShippingPresets>("/settings/shipping-presets"),
    createShippingPreset: (preset: ShippingPresetInput) =>
      postJson<ShippingPresets>("/settings/shipping-presets", preset),
    updateShippingPreset: (id: string, preset: ShippingPresetInput) =>
      putJson<ShippingPresets>(`/settings/shipping-presets/${seg(id)}`, preset),
    deleteShippingPreset: (id: string) =>
      del<ShippingPresets>(`/settings/shipping-presets/${seg(id)}`),
    /** The listing with the preset's package and shipping fields; the caller saves it. */
    applyShippingPreset: (id: string, listing: ListingData) =>
      postJson<TransformedListing>(`/settings/shipping-presets/${seg(id)}/apply`, { listing }),
    listingWarnings: () => request<ListingWarnings>("/settings/listing-warnings"),
    setListingWarnings: (body: { missing_sku?: boolean }) =>
      putJson<ListingWarnings>("/settings/listing-warnings", body),
    generationComps: () => request<GenerationComps>("/settings/generation-comps"),
    setGenerationComps: (enabled: boolean) =>
      putJson<GenerationComps>("/settings/generation-comps", { enabled }),
    saleDetection: () => request<SaleDetectionStatus>("/settings/sale-detection"),
    setSaleDetection: (marketplace: string, enabled: boolean) =>
      putJson<SaleDetectionStatus>("/settings/sale-detection", { marketplace, enabled }),
    setSaleAutodelist: (autodelist: boolean) =>
      putJson<SaleDetectionStatus>("/settings/sale-detection", { autodelist }),
    setSaleAutoAdjustQuantity: (autoAdjustQuantity: boolean) =>
      putJson<SaleDetectionStatus>("/settings/sale-detection", { auto_adjust_quantity: autoAdjustQuantity }),
    provider: () => request<ProviderStatus>("/settings/provider"),
    setProvider: (apiKey: string) =>
      putJson<OkResponse>("/settings/provider", { api_key: apiKey }),
    deleteKey: () => del<OkResponse>("/settings/provider/key"),
    testConnection: () => postJson<ProviderTestResult>("/settings/provider/test"),
    testMimo: () =>
      postJson<ProviderTestResult>("/settings/provider/mimo/test"),
    setPreferredProvider: (order: {
      primary: ListingProviderId;
      fallback?: ListingProviderId | "none" | null;
    }) =>
      putJson<{ ok: boolean; primary: ListingProviderId; fallback: ListingProviderId | "none" }>("/settings/provider/preferred", order),
    setPhotoProvider: (choice: PhotoProviderChoice) =>
      putJson<{ ok: boolean; photo_provider: PhotoProviderChoice }>("/settings/provider/photos", { choice }),
    brave: () => request<{ configured: boolean; masked_key: string | null }>("/settings/brave"),
    setBrave: (apiKey: string) =>
      putJson<{ ok: boolean; configured: boolean; masked_key: string | null }>("/settings/brave", { api_key: apiKey }),
    deleteBrave: () =>
      del<{ ok: boolean; configured: boolean; masked_key: string | null }>("/settings/brave"),
    testBrave: () => postJson<{ ok: boolean; error?: string | null }>("/settings/brave/test"),
    photoroom: () => request<PhotoroomKeyStatus>("/settings/photoroom"),
    setPhotoroom: (apiKey: string) =>
      putJson<PhotoroomKeyStatus>("/settings/photoroom", { api_key: apiKey }),
    deletePhotoroom: () => del<PhotoroomKeyStatus>("/settings/photoroom"),
    cursor: () => request<{ configured: boolean; masked_key: string | null }>("/settings/cursor"),
    setCursor: (apiKey: string) =>
      putJson<{ ok: boolean; configured: boolean; masked_key: string | null }>("/settings/cursor", { api_key: apiKey }),
    deleteCursor: () =>
      del<{ ok: boolean; configured: boolean; masked_key: string | null }>("/settings/cursor"),
    testCursor: () => postJson<{ ok: boolean; error?: string | null }>("/settings/cursor/test"),
    aiKeys: () => request<{ providers: AIKeyProvider[] }>("/settings/ai-keys"),
    setAIKey: (id: KeyProviderId, apiKey: string) =>
      putJson<{ ok: boolean }>(`/settings/ai-keys/${seg(id)}`, { api_key: apiKey }),
    deleteAIKey: (id: KeyProviderId) => del<{ ok: boolean }>(`/settings/ai-keys/${seg(id)}`),
    testAIKey: (id: KeyProviderId) =>
      postJson<{ ok: boolean; error?: string | null }>(`/settings/ai-keys/${seg(id)}/test`),
    aiKeyModels: (id: KeyProviderId) => request<AIKeyModels>(`/settings/ai-keys/${seg(id)}/models`),
    setAIKeyModels: (
      id: KeyProviderId,
      models: { vision_model?: string; listing_model?: string; reasoning_effort?: string },
    ) =>
      putJson<{ ok: boolean; vision_model?: string; listing_model?: string }>(`/settings/ai-keys/${seg(id)}/models`, models),
    openRouterSignIn: () => postJson<{ authorize_url: string }>("/settings/ai-keys/openrouter/sign-in"),
    chatgptLogin: () => postJson<ChatGPTPendingLogin>("/settings/chatgpt/login"),
    chatgptCancelLogin: () => del<OkResponse>("/settings/chatgpt/login"),
    chatgptLogout: () => del<OkResponse>("/settings/chatgpt"),
    /** WebSocket that runs `claude auth login` for the sign-in terminal. */
    claudeLoginTerminalUrl: (cols: number, rows: number) => {
      const scheme = window.location.protocol === "https:" ? "wss" : "ws";
      return `${scheme}://${window.location.host}${BASE}/settings/claude/terminal?cols=${cols}&rows=${rows}`;
    },
    managedUsage: (period = "30d") => request<ManagedUsage>(`/settings/managed-usage?period=${period}`),
    managedUsageCsv: (period: string) => `${BASE}/settings/managed-usage.csv?period=${period}`,
    subscription: () => request<SubscriptionSummary>("/settings/subscription"),
    /** Each provider's subscription usage. `refresh` skips the server's short cache. */
    usageLimits: (refresh = false) =>
      request<{ ok: boolean; providers: ProviderUsageLimits[] }>(
        `/settings/usage-limits${refresh ? "?refresh=1" : ""}`,
      ),
    claudeModels: () =>
      request<{
        models: { value: string; label: string; efforts: string[] }[];
        vision_model: string;
        listing_model: string;
        effort: string | null;
        efforts: string[];
        error?: string | null;
      }>("/settings/claude/models"),
    setClaudeModels: (models: { vision_model?: string; listing_model?: string; effort?: string }) =>
      putJson<OkResponse>("/settings/claude/models", models),
    chatgptModels: () =>
      request<{
        models: string[];
        vision_model: string;
        listing_model: string;
        reasoning_effort: string;
        reasoning_efforts: string[];
        error?: string | null;
      }>("/settings/chatgpt/models"),
    setChatGPTModels: (models: { vision_model?: string; listing_model?: string; reasoning_effort?: string }) =>
      putJson<{ ok: boolean; vision_model: string; listing_model: string; reasoning_effort: string }>("/settings/chatgpt/models", models),
    cursorModels: () =>
      request<{
        models: string[];
        /** Cursor's display name for each model id, where the catalog gives one. */
        labels?: Record<string, string>;
        vision_model: string;
        listing_model: string;
        reasoning: { param: string; options: { value: string; label: string }[]; value: string } | null;
        error?: string | null;
      }>("/settings/cursor/models"),
    setCursorModels: (models: { vision_model?: string; listing_model?: string; reasoning_effort?: string }) =>
      putJson<{ ok: boolean; vision_model: string; listing_model: string }>("/settings/cursor/models", models),
    /** Hosted only: whether this seller shares listing-quality counts. Off until they turn it on. */
    listingQualityConsent: (options?: ReadOptions) =>
      read<ListingQualityConsent>("/listing-quality/consent", options),
    setListingQualityConsent: (enabled: boolean) => putJson<ListingQualityConsent>("/listing-quality/consent", { enabled }),
    sellerRegion: () => read<SellerRegion>("/settings/seller-region"),
    setSellerRegion: (country: SellerCountry) => putJson<SellerRegion>("/settings/seller-region", { country }),
    marketplaces: () =>
      request<{
        available: { id: string; label: string; fillable: boolean }[];
        selected: string[];
        fillable: string[];
      }>("/settings/marketplaces"),
    setMarketplaces: (selected: string[]) =>
      putJson<{
        ok: boolean;
        available: { id: string; label: string; fillable: boolean }[];
        selected: string[];
        fillable: string[];
      }>("/settings/marketplaces", { selected }),
    packageDimensions: () =>
      request<{ length: number; width: number; height: number }>("/settings/package-dimensions"),
    setPackageDimensions: (dimensions: { length: number; width: number; height: number }) =>
      putJson<{ ok: boolean; length: number; width: number; height: number }>("/settings/package-dimensions", dimensions),
    shipsFromZip: () => request<{ zip: string }>("/settings/ships-from-zip"),
    setShipsFromZip: (zip: string) =>
      putJson<{ ok: boolean; zip: string }>("/settings/ships-from-zip", { zip }),
    listingDefaults: () =>
      request<{ defaults: Record<string, { value: string; label: string }> }>("/settings/listing-defaults"),
    setListingDefault: (body: { path: string; value: string; label?: string }) =>
      putJson<{ ok: boolean; defaults: Record<string, { value: string; label: string }> }>("/settings/listing-defaults", body),
    clearListingDefault: (path: string) =>
      del<{ ok: boolean; defaults: Record<string, { value: string; label: string }> }>(`/settings/listing-defaults?path=${seg(path)}`),
    ebayInventoryLocation: () => request<{ location: string }>("/settings/ebay-inventory-location"),
    hiddenFields: (conversationId?: string) =>
      request<{
        always: { marketplace: string; field: string; label: string }[];
        listing: { marketplace: string; field: string; label: string }[];
      }>(`/settings/hidden-fields${conversationId ? `?conversation_id=${seg(conversationId)}` : ""}`),
    hideField: (body: {
      marketplace: string;
      field: string;
      label?: string;
      scope: "always" | "listing";
      conversation_id?: string;
    }) =>
      putJson<{
        ok: boolean;
        always: { marketplace: string; field: string; label: string }[];
        listing: { marketplace: string; field: string; label: string }[];
      }>("/settings/hidden-fields", body),
    showField: (body: {
      marketplace: string;
      field: string;
      scope: "always" | "listing";
      conversation_id?: string;
    }) =>
      del<{
        ok: boolean;
        always: { marketplace: string; field: string; label: string }[];
        listing: { marketplace: string; field: string; label: string }[];
      }>("/settings/hidden-fields", body),
    restoreAllHiddenFields: (conversationId?: string) =>
      postJson<{
        ok: boolean;
        always: { marketplace: string; field: string; label: string }[];
        listing: { marketplace: string; field: string; label: string }[];
      }>("/settings/hidden-fields/restore-all", { conversation_id: conversationId }),
    restoreMatchingHiddenFields: (
      fields: { marketplace: string; field: string }[],
      conversationId?: string,
    ) =>
      postJson<{
        ok: boolean;
        always: { marketplace: string; field: string; label: string }[];
        listing: { marketplace: string; field: string; label: string }[];
      }>("/settings/hidden-fields/restore-matching", { fields, conversation_id: conversationId }),
    dismissSetupGuide: () =>
      postJson<{ ok: boolean; dismissed: boolean }>("/settings/setup-guide/dismiss"),
    dataFolder: () =>
      request<{ path: string; contains: string[]; secrets: string }>("/settings/data-folder"),
    database: () => request<DatabaseReport>("/settings/database"),
    pruneDatabase: () =>
      postJson<DatabaseReport>("/settings/database/prune"),
    ui: () =>
      request<{
        ok: boolean;
        recent_vendoo_labels: string[];
        settled_shelf_expanded: boolean;
        hidden_vendoo_labels: string[];
        theme: "dark" | "light" | "system";
        jev_field_review: boolean;
        listing_names: ListingNames;
        model_favorites: ModelFavorite[];
        stale_listing_days: number;
        label_colors: Record<string, LabelColor>;
      }>("/settings/ui"),
    setUi: (body: {
      recent_vendoo_labels?: string[];
      settled_shelf_expanded?: boolean;
      theme?: "dark" | "light" | "system";
      jev_field_review?: boolean;
      listing_names?: ListingNames;
      remember_labels?: string | string[];
      restore_labels?: string[];
      forget_label?: string;
      model_favorites?: ModelFavorite[];
      stale_listing_days?: number;
      label_colors?: Record<string, LabelColor>;
    }) =>
      putJson<{
        ok: boolean;
        recent_vendoo_labels: string[];
        settled_shelf_expanded: boolean;
        hidden_vendoo_labels: string[];
        theme: "dark" | "light" | "system";
        jev_field_review: boolean;
        listing_names: ListingNames;
        model_favorites: ModelFavorite[];
        stale_listing_days: number;
        label_colors: Record<string, LabelColor>;
      }>("/settings/ui", body),
    formulas: () => request<ListingFormulas>("/settings/formulas"),
    setFormulas: (body: ListingFormulasUpdate) =>
      putJson<ListingFormulas>("/settings/formulas", body),
    agent: () => request<AgentConnectionStatus>("/settings/agent"),
    testAgent: () => postJson<AgentConnectionTest>("/settings/agent/test"),
    mcpTokens: {
      list: () => request<{ tokens: McpAccessToken[] }>("/settings/mcp-tokens"),
      create: (body: { name: string; expires_in_days?: number | null; permissions?: McpTokenPermissions }) =>
        postJson<McpTokenCreateResponse>("/settings/mcp-tokens", body),
      updatePermissions: ({ tokenId, permissions }: { tokenId: string; permissions: Partial<McpTokenPermissions> }) =>
        patchJson<McpAccessToken>(`/settings/mcp-tokens/${seg(tokenId)}`, { permissions }),
      revoke: (tokenId: string) =>
        del<{ ok: boolean }>(`/settings/mcp-tokens/${seg(tokenId)}`),
    },
    mcpConnections: {
      list: () => request<{ connections: McpConnection[] }>("/settings/mcp-connections"),
      approve: ({ clientId, clientName, permissions, enable = false }: { clientId: string; clientName: string | null; permissions: McpTokenPermissions; enable?: boolean }) =>
        putJson<McpConnection>(`/settings/mcp-connections/${seg(clientId)}`, { client_name: clientName, permissions, enable }),
      updatePermissions: ({ clientId, permissions }: { clientId: string; permissions: Partial<McpTokenPermissions> }) =>
        patchJson<McpConnection>(`/settings/mcp-connections/${seg(clientId)}`, { permissions }),
      disconnect: (clientId: string) =>
        del<McpConnectionRevoked>(`/settings/mcp-connections/${seg(clientId)}`),
    },
    tailscale: () =>
      request<{
        available: boolean;
        installed: boolean;
        enabled: boolean;
        https_port: number;
        target: string;
        dns_name: string | null;
        url: string | null;
        state: string;
        error: string | null;
        funnel: boolean;
      }>("/settings/tailscale"),
    enableTailscale: () =>
      postJson<{
        available: boolean;
        installed: boolean;
        enabled: boolean;
        https_port: number;
        target: string;
        dns_name: string | null;
        url: string | null;
        state: string;
        error: string | null;
        funnel: boolean;
      }>("/settings/tailscale/enable"),
    disableTailscale: () =>
      postJson<{
        available: boolean;
        installed: boolean;
        enabled: boolean;
        https_port: number;
        target: string;
        dns_name: string | null;
        url: string | null;
        state: string;
        error: string | null;
        funnel: boolean;
      }>("/settings/tailscale/disable"),
    errorLogs: () => request<{ entries: StudioErrorLogEntry[] }>("/settings/error-logs"),
    errorEmailDelivery: () => request<{
      visible: boolean;
      state?: "disabled" | "needs_budget" | "ready" | "quota_paused" | "delivery_failed" | "budget_exhausted";
      daily_limit?: number;
      used?: number;
      pending?: number;
      resume_at?: number | null;
      last_error?: string | null;
      last_success_at?: number | null;
      dropped?: number;
    }>("/error-reports/delivery"),
    clearErrorLogs: () => del<{ ok: boolean }>("/settings/error-logs"),
  },

  extension: {
    status: () =>
      request<{
        connected: boolean;
        paired: boolean;
        version?: string | null;
        expected_version?: string | null;
        expected_build?: string | null;
        build?: string | null;
        up_to_date?: boolean;
        reload_pending?: boolean;
        files_in_sync?: boolean;
        version_mismatch?: boolean;
        load_path?: string | null;
        duplicate_bridge?: boolean;
        runs_marketplace_actions?: boolean;
      }>("/extension/status"),
    pairingToken: () => request<{ token: string }>("/extension/pairing-token"),
    reload: () => postJson<{ ok: boolean; sent: boolean }>("/extension/reload"),
  },

  desktop: {
    chrome: () =>
      request<{
        available: boolean;
        browser: string | null;
        extension_dir: string;
        profile?: string;
        profile_dir?: string;
      }>("/desktop/chrome"),
    connectChrome: () =>
      postJson<{
        ok: boolean;
        connected?: boolean;
        extension_reload?: boolean;
        via?: string;
      }>("/desktop/chrome/connect"),
  },

  updates: {
    status: () =>
      request<{
        available: boolean;
        packaged?: boolean;
        behind?: number;
        ahead?: number;
        branch?: string;
        local_sha?: string;
        remote_sha?: string;
        remote_ref?: string;
        summary?: string;
        commits?: string[];
        short_sha?: string;
        on_ref?: boolean;
        dirty?: string[];
        error?: string | null;
      }>("/updates"),
    progress: () =>
      request<{
        status: "idle" | "downloading" | "downloaded" | "installing" | "error";
        download_percent: number | null;
        sha: string | null;
        error: string | null;
      }>("/updates/progress"),
    download: () =>
      postJson<{ ok: boolean; updated: boolean; prepared?: boolean; sha?: string }>("/updates/download"),
    restart: () =>
      postJson<{ ok: boolean; updated: boolean; sha?: string; reloading?: boolean }>("/updates/restart"),
    apply: () =>
      postJson<{ ok: boolean; updated: boolean; sha?: string; reloading?: boolean }>("/updates/apply"),
    versions: () => request<PublishedVersions>("/updates/versions"),
    versionPlan: (tag: string) => request<VersionPlan>(`/updates/versions/${seg(tag)}/plan`),
    installVersion: (tag: string, snapshot?: string | null) =>
      postJson<{ ok: boolean; updated: boolean; version?: string; reloading?: boolean; database_restored?: boolean }>("/updates/versions/install", { tag, snapshot: snapshot ?? null }),
  },

  home: {
    summary: (timezone = browserTimeZone()) =>
      request<HomeSummaryResponse>(`/home?timezone=${seg(timezone)}`),
    upsertGoal: (
      body: GoalInput,
      timezone = browserTimeZone(),
    ) =>
      postJson<HomeMutationResponse>(`/home/goals?timezone=${seg(timezone)}`, body),
    updateGoal: (
      goalId: string,
      body: GoalUpdate,
      timezone = browserTimeZone(),
    ) =>
      patchJson<HomeMutationResponse>(`/home/goals/${seg(goalId)}?timezone=${seg(timezone)}`, body),
    deleteGoal: (goalId: string, timezone = browserTimeZone()) =>
      del<HomeMutationResponse>(`/home/goals/${seg(goalId)}?timezone=${seg(timezone)}`),
    dismissAttention: (itemKey: string, kind: string, _timezone = browserTimeZone()) =>
      postJson<AttentionSnoozeResult>("/home/attention/dismiss", { item_key: itemKey, kind } satisfies AttentionSnoozeInput),
    resolveAttention: (item: Pick<AttentionItem, "key" | "kind" | "fingerprint">) =>
      postJson<AttentionResolveResult>("/home/attention/resolve", {
          item_key: item.key, kind: item.kind, fingerprint: item.fingerprint ?? "",
        } satisfies AttentionResolveInput),
    restoreAttention: (itemKey: string, _timezone = browserTimeZone()) =>
      postJson<AttentionRestoreResult>("/home/attention/restore", { item_key: itemKey } satisfies AttentionRestoreInput),
    setAttentionPreferences: (hiddenKinds: AttentionKind[]) =>
      putJson<AttentionPreferencesResult>("/home/attention/preferences", { hidden_kinds: hiddenKinds } satisfies AttentionPreferencesInput),
  },

  changelog: () =>
    request<{
      version: string;
      entries: { version: string; date: string | null; body: string }[];
    }>("/changelog"),
};
