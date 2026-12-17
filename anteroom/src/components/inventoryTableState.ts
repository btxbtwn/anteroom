import { useSyncExternalStore } from "react";
import type { NativeMarketplace } from "../api/nativeMarketplaces";
import {
  DEFAULT_LISTING_FILTERS,
  LISTING_SORTS,
  LISTING_STATUS_TABS,
  type ListingSortId,
  type ListingStatusFilter,
} from "./inventoryFilters";
import { NO_TABLE_FILTERS, type TableFilters } from "./InventoryTableFilters";
import { inventoryViewStorageKey, onInventoryViewScopeChange } from "../lib/inventoryViewStorage";

export type InventoryTableTab = "overview" | NativeMarketplace;

export interface InventoryTableView {
  tab: InventoryTableTab;
  status: ListingStatusFilter;
  sort: ListingSortId;
  filters: TableFilters;
}

export const DEFAULT_INVENTORY_TABLE_VIEW: InventoryTableView = {
  tab: "overview",
  status: DEFAULT_LISTING_FILTERS.status,
  sort: DEFAULT_LISTING_FILTERS.sort,
  filters: NO_TABLE_FILTERS,
};

const VIEW_STORAGE_KEY = "anteroom.inventoryTable.v1";
const SCROLL_STORAGE_KEY = "anteroom.inventoryTableScroll.v1";
const TABLE_TABS: ReadonlySet<string> = new Set<InventoryTableTab>([
  "overview", "ebay", "poshmark", "mercari", "depop", "etsy",
]);

function storage(): Storage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

function readStored(base: string): string | null {
  const key = inventoryViewStorageKey(base);
  if (!key) return null;
  try {
    return storage()?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function writeStored(base: string, value: string | null): void {
  const key = inventoryViewStorageKey(base);
  if (!key) return;
  try {
    const store = storage();
    if (!store) return;
    if (value === null) store.removeItem(key);
    else store.setItem(key, value);
  } catch {
    // Storage blocked or full: the table still remembers its view until reload.
  }
}

function stringList(value: unknown, fallback: readonly string[]): string[] {
  return Array.isArray(value)
    ? value.filter((entry): entry is string => typeof entry === "string")
    : [...fallback];
}

function bool(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

export function sanitizeInventoryTableFilters(value: unknown): TableFilters {
  const raw = value && typeof value === "object" ? value as Record<string, unknown> : {};
  return {
    favorites: bool(raw.favorites, NO_TABLE_FILTERS.favorites),
    flaggedForEdit: bool(raw.flaggedForEdit, NO_TABLE_FILTERS.flaggedForEdit),
    marketplaces: stringList(raw.marketplaces, NO_TABLE_FILTERS.marketplaces),
    notListedMarketplaces: stringList(raw.notListedMarketplaces, NO_TABLE_FILTERS.notListedMarketplaces),
    notListed: bool(raw.notListed, NO_TABLE_FILTERS.notListed),
    needsAction: bool(raw.needsAction, NO_TABLE_FILTERS.needsAction),
    labels: stringList(raw.labels, NO_TABLE_FILTERS.labels),
    excludeLabels: stringList(raw.excludeLabels, NO_TABLE_FILTERS.excludeLabels),
    inactive: bool(raw.inactive, NO_TABLE_FILTERS.inactive),
    priceDrift: bool(raw.priceDrift, NO_TABLE_FILTERS.priceDrift),
    atPriceFloor: bool(raw.atPriceFloor, NO_TABLE_FILTERS.atPriceFloor),
    missingSku: bool(raw.missingSku, NO_TABLE_FILTERS.missingSku),
  };
}

function sanitizeView(value: unknown): InventoryTableView {
  const raw = value && typeof value === "object" ? value as Record<string, unknown> : {};
  return {
    tab: typeof raw.tab === "string" && TABLE_TABS.has(raw.tab)
      ? raw.tab as InventoryTableTab
      : DEFAULT_INVENTORY_TABLE_VIEW.tab,
    status: LISTING_STATUS_TABS.includes(raw.status as ListingStatusFilter)
      ? raw.status as ListingStatusFilter
      : DEFAULT_INVENTORY_TABLE_VIEW.status,
    sort: LISTING_SORTS.some((option) => option.id === raw.sort)
      ? raw.sort as ListingSortId
      : DEFAULT_INVENTORY_TABLE_VIEW.sort,
    filters: sanitizeInventoryTableFilters(raw.filters),
  };
}

function loadView(): InventoryTableView | null {
  const raw = readStored(VIEW_STORAGE_KEY);
  if (!raw) return null;
  try {
    return sanitizeView(JSON.parse(raw));
  } catch {
    return null;
  }
}

const loadedView = loadView();
let state: InventoryTableView = loadedView ?? DEFAULT_INVENTORY_TABLE_VIEW;
let initialized = loadedView !== null;
const listeners = new Set<() => void>();

function persistView(): void {
  writeStored(VIEW_STORAGE_KEY, JSON.stringify(state));
}

function emit(next: InventoryTableView): void {
  if (next === state) return;
  state = next;
  persistView();
  listeners.forEach((listener) => listener());
}

export function initializeInventoryTableTab(initialTab: InventoryTableTab): void {
  if (initialized) return;
  initialized = true;
  if (initialTab !== state.tab) state = { ...state, tab: initialTab };
}

export function getInventoryTableView(): InventoryTableView {
  return state;
}

export function setInventoryTableTab(tab: InventoryTableTab): void {
  if (tab === state.tab) return;
  emit({ ...state, tab });
}

export function setInventoryTableStatus(status: ListingStatusFilter): void {
  if (status === state.status) return;
  emit({ ...state, status });
}

export function setInventoryTableSort(sort: ListingSortId): void {
  if (sort === state.sort) return;
  emit({ ...state, sort });
}

export function setInventoryTableFilters(filters: TableFilters): void {
  if (filters === state.filters) return;
  emit({ ...state, filters });
}

function loadScroll(): number {
  const raw = readStored(SCROLL_STORAGE_KEY);
  const value = raw === null ? 0 : Number(raw);
  return Number.isFinite(value) && value > 0 ? Math.round(value) : 0;
}

let scrollTop = loadScroll();
let scrollTimer: ReturnType<typeof setTimeout> | undefined;

function persistScroll(): void {
  writeStored(SCROLL_STORAGE_KEY, scrollTop > 0 ? String(scrollTop) : null);
}

/** Where the table was scrolled, shared across unmounts and saved for a reload. */
export function getInventoryTableScrollTop(): number {
  return scrollTop;
}

export function setInventoryTableScrollTop(value: number): void {
  if (!Number.isFinite(value) || value < 0) return;
  const next = Math.round(value);
  if (next === scrollTop) return;
  scrollTop = next;
  if (scrollTimer !== undefined) return;
  scrollTimer = setTimeout(() => {
    scrollTimer = undefined;
    persistScroll();
  }, 120);
}

export function flushInventoryTableScroll(): void {
  if (scrollTimer !== undefined) {
    clearTimeout(scrollTimer);
    scrollTimer = undefined;
  }
  persistScroll();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useInventoryTableView(initialTab: InventoryTableTab = "overview"): InventoryTableView {
  initializeInventoryTableTab(initialTab);
  return useSyncExternalStore(subscribe, getInventoryTableView, getInventoryTableView);
}

onInventoryViewScopeChange(() => {
  if (scrollTimer !== undefined) {
    clearTimeout(scrollTimer);
    scrollTimer = undefined;
  }
  const saved = loadView();
  state = saved ?? DEFAULT_INVENTORY_TABLE_VIEW;
  initialized = saved !== null;
  scrollTop = loadScroll();
  listeners.forEach((listener) => listener());
});

export function resetInventoryTableForTest(): void {
  if (scrollTimer !== undefined) {
    clearTimeout(scrollTimer);
    scrollTimer = undefined;
  }
  writeStored(VIEW_STORAGE_KEY, null);
  writeStored(SCROLL_STORAGE_KEY, null);
  state = DEFAULT_INVENTORY_TABLE_VIEW;
  scrollTop = 0;
  initialized = false;
  listeners.forEach((listener) => listener());
}

export function reloadInventoryTableForTest(): void {
  if (scrollTimer !== undefined) {
    clearTimeout(scrollTimer);
    scrollTimer = undefined;
  }
  const saved = loadView();
  state = saved ?? DEFAULT_INVENTORY_TABLE_VIEW;
  initialized = saved !== null;
  scrollTop = loadScroll();
  listeners.forEach((listener) => listener());
}
