import { inventoryViewStorageKey, onInventoryViewScopeChange } from "../../lib/inventoryViewStorage";

/** Where the listings sidebar was scrolled, kept across hide/show and reload. */
export type ListingScrollMode = "desktop" | "mobile";

const STORAGE_KEY = "anteroom.listingScroll.v1";

interface ScrollMemory {
  desktop: number;
  mobile: number;
}

function readStorage(): string | null {
  const key = inventoryViewStorageKey(STORAGE_KEY);
  if (!key) return null;
  try {
    return globalThis.sessionStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function writeStorage(value: ScrollMemory): void {
  const key = inventoryViewStorageKey(STORAGE_KEY);
  if (!key) return;
  try {
    if (value.desktop > 0 || value.mobile > 0) {
      globalThis.sessionStorage?.setItem(key, JSON.stringify(value));
    } else {
      globalThis.sessionStorage?.removeItem(key);
    }
  } catch {
    // Storage blocked or full: the sidebar still remembers scroll until reload.
  }
}

function sanitize(value: unknown): ScrollMemory {
  const raw = value && typeof value === "object" ? value as Record<string, unknown> : {};
  const position = (entry: unknown) =>
    typeof entry === "number" && Number.isFinite(entry) && entry > 0 ? Math.round(entry) : 0;
  return { desktop: position(raw.desktop), mobile: position(raw.mobile) };
}

function load(): ScrollMemory {
  const stored = readStorage();
  if (!stored) return { desktop: 0, mobile: 0 };
  try {
    return sanitize(JSON.parse(stored));
  } catch {
    return { desktop: 0, mobile: 0 };
  }
}

let memory = load();
let timer: ReturnType<typeof setTimeout> | undefined;

function persist(): void {
  writeStorage(memory);
}

export function getListingScroll(mode: ListingScrollMode): number {
  return memory[mode];
}

export function setListingScroll(mode: ListingScrollMode, value: number): void {
  if (!Number.isFinite(value) || value < 0) return;
  const next = Math.round(value);
  if (next === memory[mode]) return;
  memory = { ...memory, [mode]: next };
  if (timer !== undefined) return;
  timer = setTimeout(() => {
    timer = undefined;
    persist();
  }, 120);
}

export function flushListingScroll(): void {
  if (timer !== undefined) {
    clearTimeout(timer);
    timer = undefined;
  }
  persist();
}

onInventoryViewScopeChange(() => {
  if (timer !== undefined) {
    clearTimeout(timer);
    timer = undefined;
  }
  memory = load();
});

export function resetListingScrollForTest(): void {
  if (timer !== undefined) {
    clearTimeout(timer);
    timer = undefined;
  }
  const key = inventoryViewStorageKey(STORAGE_KEY);
  try {
    if (key) globalThis.sessionStorage?.removeItem(key);
  } catch {
    // Storage unavailable in tests.
  }
  memory = { desktop: 0, mobile: 0 };
}

export function reloadListingScrollForTest(): void {
  if (timer !== undefined) {
    clearTimeout(timer);
    timer = undefined;
  }
  memory = load();
}
