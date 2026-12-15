import type { DraftSchedule } from "./contract.gen";

/** A scheduled task the seller confirmed, or a draft that has not been confirmed. */

export type AutomationStatus = "draft" | "active" | "paused" | "completed";

export interface AutomationAction {
  type: "regenerate" | "update_fields" | "price" | "delist" | "relist";
  mode?: "amount" | "percent";
  value?: number | null;
  floor?: number | null;
  floor_percent?: number | null;
  repeat?: "once" | "step";
  fields?: Record<string, string>;
}

export interface AutomationSchedule {
  kind: "once" | "daily" | "weekly";
  at?: string;
  time?: string;
  weekdays?: number[];
}

export interface AutomationFilters {
  category?: string;
  department?: string;
  brand?: string;
  min_age_days?: number;
  max_age_days?: number;
  status?: string;
  conversation_ids?: string[];
}

export interface Automation {
  id: string;
  name: string;
  prompt: string | null;
  status: AutomationStatus;
  timezone: string;
  schedule: AutomationSchedule;
  filters: AutomationFilters;
  actions: AutomationAction[];
  marketplaces: string[];
  price_repeat?: "once" | "step" | null;
  summary: string;
  confirmed_at: string | null;
  next_run_at: string | null;
  last_run_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

/** What a sentence turned into. Nothing is saved until the seller confirms it. */
export interface AutomationDraft {
  op?: string;
  id?: string;
  name: string;
  prompt: string;
  timezone: string;
  schedule: AutomationSchedule | null;
  filters: AutomationFilters;
  actions: AutomationAction[];
  marketplaces: string[];
  price_repeat?: "once" | "step" | null;
  issues: string[];
  ready: boolean;
  summary?: string;
}

export interface AutomationPreviewItem {
  conversation_id: string;
  title: string;
  include: boolean;
  skip_reason: string | null;
  age_days: number | null;
  listed_at?: string | null;
  listed_source?: string | null;
  price: number | null;
  next_price: number | null;
  original_price: number | null;
  marketplaces: string[];
}

export interface AutomationPreview {
  ready: boolean;
  issues: string[];
  summary: string;
  count: number;
  items: AutomationPreviewItem[];
}

export interface AutomationRunItem {
  conversation_id: string;
  title?: string;
  ok: boolean;
  error?: string | null;
  state?: string | null;
  down?: string[];
  price?: number | null;
  next_price?: number | null;
}

export interface AutomationRun {
  id: string;
  automation_id: string;
  origin: string;
  status: string;
  dry_run: boolean;
  attempt_count: number;
  scheduled_for: string | null;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  items: AutomationRunItem[];
  job_ids: string[];
}

export interface AutomationHistory {
  automation_id: string;
  runs: AutomationRun[];
}

/** The body create, update, and preview accept. `activate` confirms it may run. */
export interface AutomationBody {
  name?: string;
  prompt?: string;
  timezone?: string;
  schedule?: AutomationSchedule;
  filters?: AutomationFilters;
  actions?: AutomationAction[];
  marketplaces?: string[];
  price_repeat?: "once" | "step";
  activate?: boolean;
}

/** An automation an assistant answer drafted. It stays proposed until the seller confirms it. */
export interface AssistantAutomation {
  status: "proposed" | "confirmed" | "dismissed";
  proposal?: AutomationDraft;
  automation_id?: string;
}

/** One immutable item/action/marketplace proposal waiting for seller approval. */
export interface AutomationApproval {
  id: string;
  automation_id: string;
  conversation_id: string;
  title: string | null;
  revision_id: string | null;
  action: "publish" | "delist" | "relist" | "update";
  targets: Record<string, { listing_id: string | null; url: string | null; state: string | null; sold_here: boolean | null }>;
  review_token: string;
  marketplaces: string[];
  status: string;
  state: string;
  /** What an Update changes, with each named marketplace's expected price. */
  changes?: {
    price: { before: number | null; after: number | null } | null;
    fields: { field: string; before: string | null; after: string | null }[];
    marketplaces: { marketplace: string; before: number | null; after: number | null }[];
  } | null;
  result?: { ok?: boolean; state?: string | null; error?: string | null; down?: string[];
    detail?: Array<{ detail?: { warning?: string } }> };
}
export interface BulkApprovalResult {
  approval_id: string;
  ok: boolean;
  approval?: AutomationApproval;
  error?: string;
}

/** A marketplace a relist left offline. */
export interface RelistGap {
  id: string;
  state: string;
  title: string | null;
  marketplace: string;
  automation_id: string;
  conversation_id: string;
  error: string | null;
}

/** The shared contract's draft schedule, always read for one draft. */
export interface DraftScheduleState extends Required<DraftSchedule> {
  conversation_id: string;
}

export type DraftScheduleMode = "specific" | "cadence";

export interface DraftScheduleCadence {
  configured: boolean;
  daily_limit: number;
  window_start: string;
  window_end: string;
  weekdays: number[];
  timezone: string;
  start_next_day: boolean;
  next_slots: string[];
  cadence_count: number;
  reflowed_count?: number;
}

export interface DraftScheduleCadenceBody {
  daily_limit: number;
  window_start: string;
  window_end: string;
  weekdays: number[];
  timezone: string;
  start_next_day: boolean;
}

export interface ScheduledPublishLog {
  id: string;
  conversation_id: string;
  title: string | null;
  revision_id: string | null;
  marketplaces: string[];
  scheduled_for: string | null;
  status: string;
  results: Record<string, unknown> | null;
  error: string | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface BulkScheduleResult {
  scheduled?: DraftScheduleState[];
  unscheduled?: DraftScheduleState[];
  failed: { conversation_id: string; error: string }[];
}

export type AutoRelistMarketplace = "poshmark" | "ebay" | "mercari" | "depop";

export interface AutoRelistFilters {
  min_likes?: number;
  max_likes?: number;
  min_price?: number;
  max_price?: number;
  conditions?: string[];
  keywords?: string[];
  labels?: string[];
}

interface RelistRefreshSettings {
  refresh_enabled: boolean;
  replace_locked_copy: boolean;
  max_refresh_cycles: number;
  max_regenerations_per_day: number;
}

export interface RelistRefresh {
  id: string;
  conversation_id: string;
  title: string | null;
  marketplace: AutoRelistMarketplace;
  status: string;
  reason: string | null;
  cycles: number;
}

export interface AutoRelistRule extends RelistRefreshSettings {
  id?: string;
  marketplace: AutoRelistMarketplace;
  enabled: boolean;
  min_age_days: number;
  ebay_recreate_before_gtc_minutes: number | null;
  daily_cap: number;
  price_adjust_mode: "percent" | "amount" | null;
  price_adjust_value: number | null;
  price_floor: number | null;
  filters: AutoRelistFilters;
  relisted_today: number;
  remaining_today: number;
  scheduled_count?: number;
  next_scheduled_at?: string | null;
  last_run_at: string | null;
  /** Why this marketplace's Auto-Relist leaves listings up instead of relisting them. */
  paused_reason: string | null;
}

export interface RelistScheduleCadence {
  preparation_daily_cap: number;
  configured: boolean;
  enabled: boolean;
  window_start: string;
  window_end: string;
  weekdays: number[];
  timezone: string;
  start_next_day: boolean;
  next_slots: string[];
  scheduled_count: number;
  next_scheduled_at: string | null;
  reflowed_count?: number;
}

export interface RelistScheduleCadenceBody {
  preparation_daily_cap: number;
  enabled: boolean;
  window_start: string;
  window_end: string;
  weekdays: number[];
  timezone: string;
  start_next_day: boolean;
}

export interface ScheduledRelistItem {
  id: string;
  conversation_id: string;
  title: string | null;
  marketplace: AutoRelistMarketplace;
  listing_id: string | null;
  scheduled_for: string;
  queue_position: number | null;
  price: number | null;
  proposed_price: number | null;
}

export interface AutoRelistRuleBody extends RelistRefreshSettings {
  enabled: boolean;
  confirm?: boolean;
  min_age_days: number;
  ebay_recreate_before_gtc_minutes?: number | null;
  daily_cap: number;
  price_adjust_mode?: "percent" | "amount" | null;
  price_adjust_value?: number | null;
  price_floor?: number | null;
  filters?: AutoRelistFilters;
}

export interface AutoRelistLog {
  id: string;
  conversation_id: string;
  title: string | null;
  marketplace: AutoRelistMarketplace;
  old_listing_id: string | null;
  new_listing_id: string | null;
  old_price: number | null;
  new_price: number | null;
  status: string;
  reason: string | null;
  created_at: string | null;
}
