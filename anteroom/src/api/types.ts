/** Response shapes for the Studio FastAPI backend. Keep in sync with server/anteroom/routes.
 * The shared listing contract is generated into contract.gen.ts (see contracts/README.md). */
import type { AnalyticsAds } from "./adSpend";
import type { LabelColor } from "../labelColors";

export type {
  Conversation,
  ConversationInput,
  ConversationSummary,
  CropBox,
  DeleteConversationResult,
  DirectRecord,
  ErrorDetail,
  FavoriteInput,
  FavoriteResult,
  HTTPValidationError,
  ListingDocument,
  ListingPhoto,
  ListingSave,
  ListingSaveResult,
  ListingSheetCell,
  ListingSheetResponse,
  ListingSheetRow,
  ListingValidation,
  Annotation,
  PhotoEdits,
  PhotoStudioRequest,
  PhotoStudioResult,
  Redaction,
  SizeTagReadResult,
  StudioOptions,
  VirtualModel,
  WorkspaceRuntime,
} from "./contract.gen";
import type { ListingPhoto, ListingValidation } from "./contract.gen";

export type ListingData = Record<string, unknown>;

/** AI Studio's Photoroom key: whether it can run and whose key it uses, never the key. */
export interface PhotoroomKeyStatus {
  configured: boolean;
  masked_key: string | null;
  source: "seller" | "server" | "sandbox" | null;
  available: boolean;
}

export interface Message {
  id: string;
  conversation_id: string;
  role: string;
  text: string;
  provider: string | null;
  model: string | null;
  created_at: string;
  /** Images the seller attached; served from /api/chat-attachments/{id}. */
  attachments?: ChatAttachment[];
}

/** An image attached to a chat message; the file lives in Studio's data folder. */
export interface ChatAttachment {
  id: string;
  name: string;
  mime_type: string;
  size_bytes?: number;
  width?: number | null;
  height?: number | null;
}

/** An image the composer is about to send, as a data URL. */
export interface ChatAttachmentUpload {
  name: string;
  data_url: string;
}

/** Everything still running for a listing; chat is only done when ``busy`` is false. */
export interface ConversationActivity {
  busy: boolean;
  /** Something is changing the listing. A marketplace List or Update alone is busy, not writing. */
  writing: boolean;
  items: string[];
  message_count: number;
  last_message_id: string | null;
  locked_fields?: string[];
}

export interface PhotoUploadResult {
  ok: boolean;
  count: number;
  photos: ListingPhoto[];
  errors?: string[];
  message?: string;
}

export interface OkResponse {
  ok: boolean;
}

export interface ListingRevision {
  id: string;
  source: string;
  created_at: string;
  parent_revision_id: string | null;
  title: string;
}

export interface RevisionRestoreResult extends OkResponse {
  revision_id: string;
}

export interface ListingChange {
  field: string;
  before: unknown;
  after: unknown;
}

export interface PriceDropHistoryEvent {
  from_price: number;
  to_price: number;
  percent: number;
  created_at: string;
  revision_id: string;
}

export interface PriceDropComps {
  available: boolean;
  text: string;
  market: string;
  market_midpoint: number | null;
  target_price: number | null;
  source: string;
  query: string;
}

/** One comps source's progress: ChatGPT, Cursor, MiMo, or the Brave fallback. */
export interface PriceDropCompsSource {
  source: string;
  state: "searching" | "done" | "failed" | "timeout" | string;
  sold: number;
  live: number;
  detail: string;
}

export interface PriceDropOption {
  price: number;
  /** The target that produced this price; the label uses effective_percent. */
  percent: number;
  effective_percent: number;
}

export interface PriceDropSellThrough {
  /** "category" | "brand" | "all" — how the cohort was picked. */
  scope: string;
  label: string;
  count: number;
  /** null when too few of those sales show what the price moved off. */
  median_discount_percent: number | null;
  /** How many of the cohort's sales carried a usable discount. */
  discount_count: number;
  median_days: number | null;
}

export interface PriceDropPreview {
  revision_id: string;
  current_price: number;
  sell_through: PriceDropSellThrough | null;
  age_days: number | null;
  first_price: number;
  drop_options: PriceDropOption[];
  suggested_percent: number;
  suggested_effective_percent: number;
  suggested_price: number;
  suggested_mode: "percent" | "comps" | "sell_through" | string;
  suggested_reason: string;
  percent_options: number[];
  prices_by_percent: Record<string, number>;
  comps: PriceDropComps;
  history: PriceDropHistoryEvent[];
}

export interface PriceDropApplyResult extends OkResponse {
  revision_id: string;
  price: number;
  previous_price: number | null;
  percent: number | null;
  mode: string;
  validation: ListingValidation;
}

/** One listing in a batch markdown review. ``skip_reason`` set means it cannot be dropped. */
export interface MarkdownPreviewRow {
  conversation_id: string;
  title: string;
  cover_photo_url: string | null;
  revision_id: string | null;
  current_price: number | null;
  suggested_price: number | null;
  suggested_effective_percent: number | null;
  suggested_mode: string | null;
  suggested_reason: string;
  age_days: number | null;
  skip_reason: string | null;
}

export interface MarkdownDropRequest {
  conversation_id: string;
  price: number;
  expected_revision_id: string;
}

export interface MarkdownApplyResult {
  applied: {
    conversation_id: string;
    revision_id: string;
    price: number;
    previous_price: number | null;
    valid: boolean;
  }[];
  skipped: { conversation_id: string; reason: string }[];
}

export interface Job {
  id: string;
  conversation_id: string;
  status: string;
  current_step: string | null;
  vendoo_item_id: string | null;
  vendoo_url: string | null;
  attempt_count: number;
  last_error: string | null;
  listing_title: string;
  mode?: string | null;
  blocker_fields?: Record<string, unknown>[] | null;
  send_progress?: { completed: number; total: number } | null;
  /** The agent that started it ("mcp:<name>"); null for the seller's own. */
  requested_by?: string | null;
  started_at?: string | null;
  created_at: string;
  updated_at: string;
}

/** A Sign in with ChatGPT waiting on the browser; the page can open it again. */
export interface ChatGPTPendingLogin {
  authorize_url: string;
}

export interface ChatGPTStatus {
  signed_in: boolean;
  email?: string | null;
  plan?: string | null;
  pending?: ChatGPTPendingLogin | null;
  error?: string | null;
}

export interface ClaudeStatus {
  /** Whether Claude Code, whose login Studio signs in with, is on this Mac. */
  installed: boolean;
  signed_in: boolean;
  email?: string | null;
  plan?: string | null;
  install_command: string;
}

/** Providers the seller connects with their own API key (server: ai_key_catalog.py). */
export type KeyProviderId = "openai" | "anthropic" | "gemini" | "xai" | "mistral" | "openrouter";

export type ListingProviderId = "chatgpt" | "claude" | "mimo" | "cursor" | KeyProviderId;

/** One API-key provider as Settings lists it. The key itself never leaves the server. */
export interface AIKeyProvider {
  id: KeyProviderId;
  label: string;
  key_url: string;
  key_hint: string;
  /** Searches the web itself, so sold comps need no Brave key. */
  web_search: boolean;
  /** Offers its own sign-in that hands Anteroom a key (OpenRouter). */
  sign_in: boolean;
  masked_key: string | null;
  vision_model: string;
  listing_model: string;
}

export interface AIKeyModels {
  models: string[];
  /** The provider's own display name for each model id (OpenRouter supplies these). */
  labels?: Record<string, string>;
  vision_model: string;
  listing_model: string;
  /** OpenRouter's reasoning levels for the listing model, when it takes one. */
  reasoning: { options: { value: string; label: string }[]; value: string } | null;
  error: string | null;
}

/** A starred model in the composer picker, synced through the UI preferences. */
export interface ModelFavorite {
  provider: ListingProviderId;
  model: string;
}

/**
 * One rate-limit window, the shape T3 Code's ServerProviderUsageWindow uses.
 * `id` is stable per provider (`five_hour`, `primary`, `totalPercentUsed`).
 */
export interface ProviderUsageWindow {
  id: string;
  kind: "session" | "weekly" | "monthly" | "other";
  label: string;
  used_percent: number;
  resets_at?: string;
  window_duration_mins?: number;
  description?: string;
}

/**
 * A provider's subscription usage. `unavailable` tells an account that can
 * never report windows (`unsupported`) from a read that failed this time.
 */
export interface ProviderUsageLimits {
  provider: ListingProviderId;
  label: string;
  checked_at: string;
  windows: ProviderUsageWindow[];
  plan?: string;
  unavailable?: { reason: "unsupported" | "probeFailed"; message?: string };
}
export interface SubscriptionPlanFeatures {
  core_sync: boolean;
  growth_automations: boolean;
  plaid_expenses: boolean;
  mcp_access: boolean;
}

export interface SubscriptionPlanOption {
  id: string;
  name: string;
  tagline: string;
  monthly_price_cents: number;
  annual_price_cents: number;
  monthly_credits: number | null;
  credits_one_time: boolean;
  monthly_listed_items: number | null;
  features: SubscriptionPlanFeatures;
  recommended: boolean;
}

export interface SubscriptionSummary {
  plan: {
    id: string;
    name: string;
    tagline: string;
    monthly_price_cents: number;
    annual_price_cents: number;
    monthly_credits: number | null;
    credits_one_time: boolean;
    monthly_listed_items: number | null;
    features: SubscriptionPlanFeatures;
    billing_interval: "monthly" | "annual";
    unlimited: boolean;
  };
  period: string;
  resets_at: string;
  limits_enforced: boolean;
  credits: {
    used: number;
    limit: number | null;
    remaining: number | null;
    one_time: boolean;
    breakdown: {
      ai_listing: { count: number; credits: number };
      photo_cutout: { count: number; credits: number };
      photo_studio: { count: number; credits: number };
      photo_refund: { count: number; credits: number };
      measurement_read: { count: number; credits: number };
      measurement_refund: { count: number; credits: number };
      comps_refresh: { count: number; credits: number };
      comps_refund: { count: number; credits: number };
    };
  };
  listed_items: {
    used: number;
    limit: number | null;
    remaining: number | null;
  };
  credit_weights: {
    ai_listing: number;
    photo_cutout: number;
    photo_studio: number;
    measurement_read: number;
    comps_refresh: number;
    manual_listing: number;
  };
  plans: SubscriptionPlanOption[];
}

/** One model or kind of photo edit inside a metered service. */
export interface ManagedUsageItem {
  label: string;
  count: number;
  usd: number;
  input_tokens: number;
  output_tokens: number;
}

export interface ManagedUsageService {
  count: number;
  usd: number;
  input_tokens: number;
  output_tokens: number;
  /** What the service was used for, costliest first; the rows add up to `usd`. */
  items: ManagedUsageItem[];
}

/** A seller's own costs on Anteroom-run services for one period. Days and months are UTC. */
export interface ManagedUsage {
  /** `30d` or a `YYYY-MM` month; `end` is exclusive. */
  period: { id: string; start: string; end: string };
  /** Months the seller can pick, newest first. */
  months: string[];
  total_usd: number;
  openrouter: ManagedUsageService;
  photoroom: ManagedUsageService;
  /** Every day of the period, oldest first, with each service's cost. */
  days: { date: string; openrouter: number; photoroom: number }[];
}
/** "same" reads photos with the listing provider. */
export type PhotoProviderChoice = "same" | ListingProviderId;

/** What the sidebar names each listing by. */
export type ListingNames = "title" | "sku";

export interface ProviderStatus {
  provider: string;
  primary: ListingProviderId;
  fallback: ListingProviderId | "none";
  photo_provider: PhotoProviderChoice;
  configured: boolean;
  masked_key: string | null;
  masked_cursor_key?: string | null;
  vision_model: string;
  listing_model: string;
  base_url: string;
  chatgpt: ChatGPTStatus;
  claude: ClaudeStatus;
}

export interface ProviderTestResult {
  ok: boolean;
  provider: string;
  error?: string;
}

/** One warning or error from Anteroom's own log. */
export interface StudioErrorLogEntry {
  id: number;
  at: string;
  level: "warning" | "error" | "critical";
  source: string;
  message: string;
  detail: string | null;
}

export interface FillLogEntry {
  id: string;
  step: string;
  marketplace: string;
  field: string;
  status: string;
  reason: string;
  selector: string;
  value_preview: string;
}

export interface FillLogReport {
  job_id: string;
  summary: Record<string, number>;
  by_marketplace: Record<string, { summary: Record<string, number>; entries: FillLogEntry[] }>;
  log_path: string | null;
}


/** One field a marketplace form renders, as Vendoo's category schema defines it. */
export interface NativeInventoryRow {
  sizeSetId: string;
  sizeId: string;
  quantity: number | string;
  sku?: string;
}

/** One eBay variation: its value for each aspect the listing varies by, stock, and optional SKU and price. */
export interface EbayVariationRow {
  values: Record<string, string>;
  quantity: number | string;
  sku?: string;
  price?: string | number;
}

/** ``ebay_specifics.variations``: one eBay listing with variations. */
export interface EbayVariations {
  aspects: string[];
  photosBy?: string;
  rows: EbayVariationRow[];
  /** Photo IDs for each value of the photos aspect. */
  photos: Record<string, string[]>;
}

/** An aspect eBay lets vary in the category, with its choices. */
export interface EbayVariationAspect {
  name: string;
  selection_only: boolean;
  options: string[];
}

export interface NativeInventorySize {
  id: string;
  label: string;
  /** First equivalent size id in another system, used when the seller switches US/AU/EU/UK. */
  equivalents?: Record<string, string>;
}

export interface NativeInventoryGroup {
  id: string;
  label: string;
  sizes: NativeInventorySize[];
  /** Sizes for each system the category offers. `sizes` stays the US list. */
  systems?: Record<string, NativeInventorySize[]>;
}

export interface MarketplaceFormField {
  key: string;
  label: string;
  value: string | string[] | number | boolean | NativeInventoryRow[] | EbayVariations;
  path?: string;
  /** "note" is text the marketplace's page shows with no control: its label and help. */
  input_type?: "number" | "boolean" | "textarea" | "inventory" | "variations" | "photos" | "note" | "cascade" | "segmented" | "badge" | "datetime-local" | "text";
  inventory_groups?: NativeInventoryGroup[];
  variation_aspects?: EbayVariationAspect[];
  min_value?: number;
  max_value?: number;
  step?: number;
  locked?: boolean;
  option_values?: Record<string, string>;
  clears?: string[];
  help?: string;
  value_constraints?: Record<string, {
    parentName?: string;
    parentValues?: string[];
    applicableForLocalizedAspectName?: string;
    applicableForLocalizedAspectValues?: string[];
  }[]>;
  required: boolean;
  multi: boolean;
  selection_only: boolean;
  options: string[];
  max_values?: number | null;
  max_length?: number | null;
  options_source?: "marketplace" | "vendoo" | "reference" | "saved";
  /** False when this row is saved data the category form does not show. Absent means it is on the form. */
  on_form?: boolean;
  /** Choice label → the heading the marketplace lists it under (Mercari's size groups). */
  option_groups?: Record<string, string>;
  /**
   * A stored value the picker cannot show → the choice it stands for. Mercari
   * lists "S (4-6)" where a tag says just "S", so a saved "S" reads as that
   * size and saving the row unchanged sends Mercari's own id.
   */
  option_aliases?: Record<string, string>;
  /** The button the marketplace's page hides this field behind ("Show more", "See title options"). */
  reveal?: string;
  /** A photos row: the page's caption under each photo slot, in order (Depop: Cover photo, Front, …). */
  slot_labels?: string[];
  /** File-dialog filter for a photos row. Depop's page takes JPEG and PNG only. */
  accept?: string;
  /** The heading this field sits under on the marketplace's own form. */
  section?: string;
  /** Half, a third or a quarter of a row, as the marketplace's form lays it out. Absent means a full row. */
  width?: "half" | "third" | "quarter";
  /** The control is half the content column and still starts its own row. */
  control_width?: "half";
  choices_loading?: boolean;
  suggested_ad_rate?: string;
  /** Department, then category, then subcategory. The closed category reads "Women Jeans". */
  cascade?: { id: string; label: string; items: unknown[] }[];
  /** A marketplace list that is the same for every listing, downloaded once (`/catalog/choice-lists`). */
  choice_list?: { name: string; version: string };
  /** Shipping-discount id to the dollars the seller pays, for Your Earnings. */
  option_amounts?: Record<string, number>;
  /** A question the page asks over several consecutive inputs ("How heavy will the package be?"). */
  group?: string;
  group_help?: string;
  /** The line the page shows under a section heading, carried on the section's first field. */
  section_help?: string;
  placeholder?: string;
  /** Text inside the input before or after the value, such as "$" or "lb". */
  prefix?: string;
  suffix?: string;
  /** The page shows no label above this input; the label stays for screen readers. */
  label_hidden?: boolean;
  /** Show the typed length beside the label, as "16/80". */
  counter?: boolean;
  /** Choices shown as radio buttons (stacked, or in one row), or a boolean shown as a button or checkbox. */
  presentation?: "radio" | "radio-row" | "button" | "checkbox";
  /** Choice label → the line the page shows under that choice. */
  option_help?: Record<string, string>;
  /** True when choosing a different category adds or removes this row. */
  category_specific?: boolean;
  /** Depop's "Hashtags: N" remaining count, beside the character counter. */
  hashtag_max?: number;
  /** The seller can keep this value as the default every new listing starts with. */
  save_as_default?: boolean;
}

/** A marketplace's form for one listing. ``known`` is false when no schema is cached. */
export interface MarketplaceForm {
  account_connected?: boolean;
  marketplace: string;
  native?: boolean;
  /** Labels are exactly the page's, required markers included, so none is added. */
  page_labels?: boolean;
  notes?: string[];
  /** A retry can restore choices missing from this otherwise usable form. */
  reload_recommended?: boolean;
  category_id: string;
  known: boolean;
  fields: MarketplaceFormField[];
}


export interface SimilarItem {
  id: string;
  title: string;
  status: string;
  brand: string | null;
  size: string | null;
  price: number | null;
  sku: string | null;
  cover_url: string | null;
}

export type SimilarReason = "same_photo" | "same_sku" | "similar_title" | "similar_photo";

export interface SimilarPair {
  first: SimilarItem;
  second: SimilarItem;
  reasons: SimilarReason[];
  score: number;
  photo_distance: number | null;
  title_score: number | null;
}

export interface SimilarItems {
  total: number;
  pairs: SimilarPair[];
}

export interface SimilarMerge {
  kept_id: string;
  merged_id: string;
  marketplaces: string[];
  sales: number;
  labels: string[];
}

/** An item live on Etsy that Etsy does not allow. Studio never delists it. */
export interface EtsyNotAllowedItem {
  conversation_id: string;
  title: string;
  when_made: string;
  who_made: string;
  listed_at: string | null;
  etsy_url: string | null;
  /** The title dates the piece, so When Made may be what is wrong. */
  title_says_vintage: boolean;
}

export interface EtsyNotAllowedResponse {
  items: EtsyNotAllowedItem[];
}

export type AnalyticsRange = "wtd" | "mtd" | "ytd" | "7d" | "30d" | "90d" | "12m" | "all" | "custom";

export interface AnalyticsInventory {
  active: number;
  draft: number;
  sold: number;
  failed: number;
  working: number;
  asking_value: number;
  cost_value: number;
  cost_known: number;
  stale_count: number;
  stale_value: number;
  undated_count: number;
}

export interface AnalyticsSales {
  count: number;
  revenue: number;
  profit: number | null;
  profit_known: number;
  fees_known: number;
  shipping_known?: number;
  revenue_known: number;
  days_known: number;
  average_price: number | null;
  median_days: number | null;
  margin: number | null;
}

export interface AnalyticsPeriod extends AnalyticsSales {
  label: string;
}

export interface AnalyticsGroup extends AnalyticsSales {
  id: string;
  label: string;
}

export interface AnalyticsLabelGroup extends AnalyticsGroup {
  color: LabelColor | null;
  spent?: number | null;
  returned?: number | null;
  pool_profit?: number | null;
  roi?: number | null;
  cost_per_item?: number | null;
  item_count?: number | null;
  warnings?: string[];
}

export interface AnalyticsLabelPool {
  id: string;
  label: string;
  color: LabelColor | null;
  currency: string;
  currencies: string[];
  mixed_currencies: boolean;
  expense_count: number;
  total_spent_cents: number;
  spent: number;
  item_count: number;
  total_units: number;
  sold_units: number;
  pooled_units: number;
  overridden_units: number;
  cost_per_item: number | null;
  pool_exceeded: boolean;
  multi_label_item_count: number;
  returned: number;
  profit: number;
  roi: number | null;
  warnings: string[];
}

export interface AnalyticsActiveListing {
  conversation_id: string;
  title: string;
  price: number;
  days_listed: number | null;
}

export interface AnalyticsAging {
  label: string;
  count: number;
  asking_value: number;
  listings: AnalyticsActiveListing[];
}

/** An active listing past the seller's stale threshold, with how deep it can go and still cover its cost. */
export interface AnalyticsStaleListing {
  conversation_id: string;
  title: string;
  days_listed: number;
  price: number;
  cost: number | null;
  /** Whole dollars that return the cost after fees; null with no cost recorded. */
  lowest_price: number | null;
  /** Null when even the everyday 25% would sell below the lowest price. */
  discount_percent: number | null;
  sale_price: number | null;
}

export interface AnalyticsSale {
  conversation_id: string;
  title: string;
  price: number | null;
  marketplace: string;
  sold_at: string | null;
  days_listed: number | null;
  /** The sale event this sale fell in, if any. */
  event: string | null;
  profit: number | null;
}

export interface InventoryAnalytics {
  range: AnalyticsRange;
  incomplete_sales: { id: string; conversation_id: string | null; title: string; missing: string[] }[];
  /** How many of those sales lack each amount, in form order. */
  missing_counts: { label: string; count: number }[];
  undated_sales: number;
  periods_truncated: boolean;
  inventory: AnalyticsInventory;
  sell_through_rate: number | null;
  units_listed?: number;
  units_sold?: number;
  window_start?: string | null;
  window_end?: string;
  window_end_exclusive?: string;
  sales: AnalyticsSales;
  previous: { start: string; end: string; sales: AnalyticsSales; units_listed?: number; units_sold?: number; sell_through_rate?: number | null } | null;
  periods: AnalyticsPeriod[];
  marketplaces: AnalyticsGroup[];
  categories: AnalyticsGroup[];
  brands: AnalyticsGroup[];
  labels: AnalyticsLabelGroup[];
  label_pools?: AnalyticsLabelPool[];
  /** Every sale-price band, low to high: budget, standard, premium, high. */
  price_tiers: AnalyticsGroup[];
  aging: AnalyticsAging[];
  stale: AnalyticsStaleListing[];
  /** Days before a listing counts as stale (Settings → Listings → Inventory). */
  stale_days?: number;
  recent: AnalyticsSale[];
  oldest: { conversation_id: string; title: string; price: number; days_listed: number }[];
  ads: AnalyticsAds;
}

export interface BackupSnapshot {
  path: string;
  name: string;
  taken_at: string;
  reason: string;
  size_bytes: number;
  compressed: boolean;
}

export interface BackupsStatus {
  snapshots: BackupSnapshot[];
  folder: string | null;
  latest: BackupSnapshot | null;
  database_bytes?: number;
  retained_bytes?: number;
  disk_free_bytes?: number;
  can_snapshot?: boolean;
  warning?: string | null;
}

export interface DatabaseTableSize {
  table: string;
  bytes: number | null;
  rows: number;
}

export interface DatabaseReport {
  path: string;
  database_bytes: number;
  tables: DatabaseTableSize[];
  ok?: boolean;
  pruned?: { vendoo_drafts: number; duplicate_events: number; deleted: number };
}

/** What a bought box, or a store's boxes together, have returned so far. */
export interface BoxTotals {
  spent: number;
  listings: number;
  listed: number;
  sold: number;
  returned: number;
  profit: number;
  roi: number | null;
  /** Of the sellable pieces when the counts are known, else of the listings made. */
  sell_through: number | null;
  /** Sold within 30, 60 and 90 days of buying; only windows the boxes are old enough for. */
  sell_through_by_age: { days: number; sold: number; of: number; rate: number | null }[];
  unsold_asking: number;
  median_days: number | null;
  /** Average sale price. */
  asp: number | null;
  /** Sales at the premium price or above. */
  sold_premium: number;
  /** Null until the seller records how many pieces were not worth listing. */
  unsellable: number | null;
  unsellable_rate: number | null;
}

export interface SourceBox extends BoxTotals {
  id: string;
  /** "raghouse", "tvf", or the name of any other store. */
  store: string;
  title: string;
  url: string | null;
  price: number;
  shipping: number;
  pieces: number | null;
  /** Pieces less the unsellable ones, once the piece count is known. */
  sellable: number | null;
  estimate_per_piece: number | null;
  list_shipping: number | null;
  bought_at: string | null;
  /** The box's delivered cost spread over its sellable pieces. */
  cost_per_piece: number | null;
}

export interface SourceStoreResults extends BoxTotals {
  store: string;
  boxes: number;
}

export interface StockLocation {
  id: string;
  name: string;
  postal_code: string;
  /** How many items are stocked here. */
  items: number;
}

export interface StockLocations {
  locations: StockLocation[];
}

export interface SourceBoxes {
  boxes: SourceBox[];
  stores: SourceStoreResults[];
}

export interface SourceBoxInput {
  store: string;
  title: string;
  price: number;
  shipping: number;
  pieces: number | null;
  unsellable?: number | null;
  url?: string | null;
  estimate_per_piece?: number | null;
  list_shipping?: number | null;
}

/** One measurement read from yardstick photos: a value only when two reads agree within 1/4 in. */
export interface MeasurementRead {
  status: "accepted" | "disagree" | "cannot_read";
  value?: number;
  reads: (number | string | null)[];
}

export interface MeasurementReadResult {
  photos_read: number;
  /** Keyed like the bulk upload's measurement fields (pitToPit, length, waist, legOpening, ...). */
  measurements: Record<string, MeasurementRead>;
}


/** A shared marketplace choice list: the parts of a form row it fills in. */
export type ChoiceList = Pick<MarketplaceFormField, "options" | "option_values" | "cascade">;
